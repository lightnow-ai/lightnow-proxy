"""Single-use storage and message bindings on an enrolled browser listener."""

import asyncio
import hmac
import json
import re
import secrets
import struct
import threading
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from urllib.parse import parse_qsl, urlsplit
from uuid import UUID

import httpx
from envoy.config.core.v3.base_pb2 import HeaderValueOption

from .browser_attachments import _bindings, _part, _headers, _require, _unique, messages, processor, service
from .text_restoration import TOKEN as _ALIAS, Restorer
from .transport_contract import CHATGPT_FILE_SEND, CHATGPT_FILE_START, MANAGED_HEADER, MAX_BODY_BYTES

_SAS = set("scid se sig ske skoid sks skt sktid skv sp sr sv".split())
_MAX_MESSAGE = 1024 * 1024
_MAX_FILE = 20 * 1024 * 1024
_PREFIX = "/lightnow-upload/"
_IDENTITY = {"authorization", "chatgpt-account-id", "oai-device-id"}
_FILTER = "x-lightnow-text-filter"
_VERSION = "chatgpt-v1"
_RESTORE_VERSION = "chatgpt-v2"


def _object(body, *, max_body_bytes):
    _require(type(body) is bytes and 0 < len(body) <= max_body_bytes)
    data = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
    _require(isinstance(data, dict))
    return data


def _verified_reply(reply, media):
    _require(reply.status_code == 200 and not reply.history and reply.headers["content-type"].split(";")[0] == media)
    _require(reply.headers.get("content-encoding", "identity") == "identity" and "trailer" not in reply.headers)


def _storage(reply):
    _verified_reply(reply, "application/json")
    data = _object(reply.content, max_body_bytes=16384)
    _require(data.keys() == {"status", "file_id", "upload_url"} and data["status"] == "success")
    uid, url = data["file_id"], data["upload_url"]
    _require(re.fullmatch(r"file_[a-f0-9]{32}", uid))
    _require(re.fullmatch(r"https://[!-~]{1,4080}", url) and "#" not in url and "\\" not in url)
    target = urlsplit(url)
    _require(re.fullmatch(r"sdmntpr[a-z]{3,26}[0-9]{0,2}\.oaiusercontent\.com", target.netloc))
    _require(target.path in {f"/files/{key}/raw" for key in (uid[5:], str(UUID(hex=uid[5:])))})
    query = _unique(parse_qsl(target.query, keep_blank_values=True, strict_parsing=True, max_num_fields=len(_SAS)))
    _require(query.keys() == _SAS and all(query.values()) and query["sr"] == "b" and query["sp"] == "w")
    return uid, url


def _library(reply, uid, name, mime):
    _verified_reply(reply, "text/event-stream")
    _require(0 < len(reply.content) <= _MAX_MESSAGE)
    pdf = mime == "application/pdf"
    # A deferred PDF reports its library ID *before* processing completes.
    phases = [("processing.started", 0), ("processing.file_ready", 20 if pdf else 100)]
    if pdf:
        phases.append(("indexing.started", 20))
    phases.append(("processing.completed", 100))
    lines = [line for line in reply.content.split(b"\n") if line.strip()]
    _require(len(lines) == len(phases))
    for i, (line, (event, progress)) in enumerate(zip(lines, phases, strict=True)):
        frame = _object(line, max_body_bytes=65536)
        _require(frame.keys() == {"event", "message", "progress", "file_id", "extra"})
        _require(frame["file_id"] == uid and frame["event"] == "file." + event)
        _require(type(frame["progress"]) in (int, float) and frame["progress"] == progress)
        if i != 2:
            _require(frame["extra"] is None)
            continue
        extra = frame["extra"]
        if pdf:
            _require(extra.pop("retrieval_indexing_deferred") is True)
        _require(extra.keys() == {"metadata_object_id", "library_file_name", "mime_type"} and extra["mime_type"] == mime)
        library, label = extra["metadata_object_id"], extra["library_file_name"]
        _require(isinstance(library, str) and 16 <= len(library) <= 256 and library.isascii() and library.isprintable())
        _require(re.fullmatch(re.escape(name[:-4]) + r"(?:\([0-9]{1,3}\))?" + re.escape(name[-4:]), label))
    return library, label


def _exact(value, expected):
    # JSON booleans and numbers must not compare equal.
    _require(json.dumps(value, sort_keys=True, allow_nan=False) == json.dumps(expected, sort_keys=True, allow_nan=False))


def _text_slot(data):
    # The hosted envelope decoder is not shipped with the native client.
    messages = data.get("messages", [])
    partial = data.get("partial_query")
    _require(data["action"] == "next" and isinstance(messages, list))
    if messages:
        _require(len(messages) == 1 and partial in (None, ""))
        message = messages[0]
    elif isinstance(partial, str):
        return data, "partial_query"
    else:
        message = partial
    content = message["content"]
    parts = content["parts"]
    _require(message["author"]["role"] == "user" and content["content_type"] == "text"
             and isinstance(parts, list) and len(parts) == 1)
    return parts, 0


@dataclass(repr=False)
class Turn:
    """Local text slots only. Never include originals in a provider request."""

    binding: str | None = None
    originals: dict[str, str] = field(default_factory=dict)
    actor: str = ""
    reply: tuple[str, str] | None = None


def _checked_body(response, original, turn=None):
    _verified_reply(response, "application/json")
    _require(response.headers.get(_FILTER) == (_VERSION if turn is None else _RESTORE_VERSION))
    body = bytearray()
    for chunk in response.iter_bytes():
        _require(len(body) + len(chunk) <= MAX_BODY_BYTES)
        body.extend(chunk)
    _require(response.headers.get("content-length", str(len(body))) == str(len(body)))
    if turn is None and body == original:
        return None
    before = _object(original, max_body_bytes=MAX_BODY_BYTES)
    after = _object(bytes(body), max_body_bytes=MAX_BODY_BYTES)
    if turn is not None:
        _require(turn.binding is None and not turn.originals and after.keys() == {"payload", "lengths", "binding"})
        binding = after["binding"]
        _require(isinstance(binding, str) and re.fullmatch(r"[a-f0-9]{64}", binding))
        lengths, after = after["lengths"], after["payload"]
        _require(isinstance(after, dict) and isinstance(lengths, dict))
    if before == after:
        if turn is not None:
            slot, index = _text_slot(before)
            _require(not lengths and isinstance(slot[index], str) and "P2_" not in slot[index])
            turn.binding = binding
        _exact(before, after)
        return None
    source, key = _text_slot(before)
    target, index = _text_slot(after)
    old, text = source[key], target[index]
    _require(isinstance(old, str) and isinstance(text, str))
    if turn is not None:
        source[key] = text
        _exact(before, after)
        wire = json.dumps(after, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
        _require(len(wire) <= MAX_BODY_BYTES)
        turn.originals.update(_bindings(old, text, lengths))
        turn.binding = binding
        return wire
    # Only omissions replaced by opaque aliases are permitted. A new literal
    # from the check response must never become part of the user's message.
    fragments = _ALIAS.split(text)
    _require(len(fragments) > 1 and old.startswith(fragments[0]) and old.endswith(fragments[-1]))
    cursor = len(fragments[0])
    for fragment in fragments[1:-1]:
        position = old.find(fragment, cursor + 1)
        _require(position > cursor)
        cursor = position + len(fragment)
    _require(cursor < len(old) - len(fragments[-1]))
    # Do not let a check response replace routing, model, tools or metadata.
    source[key] = text
    _exact(before, after)
    return bytes(body)


def _upload(data):
    name, size = data["file_name"], data["file_size"]
    _require(isinstance(name, str) and 4 < len(name) <= 255 and name.isprintable()
             and not any(ch in name for ch in '/\\"') and name == name.strip())
    _require(type(size) is int and 0 < size <= _MAX_FILE)
    mime = {".png": "image/png", ".pdf": "application/pdf"}[name[-4:].lower()]
    offset = data["timezone_offset_min"]
    _require(type(offset) is int and -840 <= offset <= 840)
    base = dict(file_name=name, mime_type=mime, entry_surface="chat_composer",
                library_persistence_mode="opportunistic", use_case="multimodal" if mime == "image/png" else "my_files")
    _exact(data, dict(base, file_size=size, client_resolved_mime_type=mime, timezone_offset_min=offset,
                      mime_resolution_source="filename_extension", reset_rate_limits=False, store_in_library=True,
                      supports_direct_azure_multipart=True, supports_web_upload_transport_layer=True,
                      supports_direct_azure_multipart_connection_sharding=False))
    return base, size


def _write(request):
    # The low-level transport never follows redirects, merges cookies or
    # emits HTTPX's client-level request log containing the signed query.
    request.extensions["timeout"] = httpx.Timeout(12).as_dict()
    with httpx.HTTPTransport(trust_env=False) as transport:
        reply = transport.handle_request(request)
        try:
            _require(reply.status_code == 201)
        finally:
            reply.close()


_REPLY_LIMIT = 65536
_END = b"data: [DONE]\n\n"
_DELTA = b"event: delta\ndata: "
_ESCAPED_ALIAS = re.compile(r"<escape>(" + _ALIAS.pattern + r")</escape>")


def _projection(body, turn):
    slot, key = _text_slot(_object(body, max_body_bytes=MAX_BODY_BYTES))
    text = slot[key]
    return _ALIAS.split(text), [turn.originals[token] for token in _ALIAS.findall(text)]


def _restore_echo(message, prompt, originals):
    """Only restore the exact user text we sent, never interpolate in a provider template."""
    if not (prompt and prompt.get("id") and message.get("id") == prompt["id"]
            and message["author"]["role"] == "user" and message.get("recipient") == "all"
            and message.get("status") == "finished_successfully" and message["content"] == prompt["content"]):
        return False
    parts = message["content"]["parts"]
    parts[0] = _ALIAS.sub(lambda m: originals[m[0]], parts[0])
    return True


def _restore_delta_v1(body, originals, request, turn):
    """Restore the visible reply and the exact local prompt echoed in this turn."""
    prompt = request["messages"][0] if request else None
    decoder = Restorer(originals, _REPLY_LIMIT)
    frames = body[:-len(_END)].split(b"\n\n")
    _require(frames[0] == b'event: delta_encoding\ndata: "v1"' and not frames[-1])
    path = operation = conversation = None
    active = succeeded = finished = complete = False
    echo = reply = None
    fragments = []
    updates = {}
    rendered = "/message/metadata/model_dil_v2"
    for index in range(1, len(frames) - 1):
        frame = frames[index]
        if frame.startswith(b"data: "):
            notice = _object(frame[6:], max_body_bytes=_REPLY_LIMIT)
            _require("type" in notice and "message" not in notice)
            if notice["type"] == "input_message":
                _require(not complete)
                if _restore_echo(notice["input_message"], prompt, originals):
                    echo = index, notice["conversation_id"], b"data: " + json.dumps(notice, allow_nan=False, separators=(",", ":")).encode()
                    prompt = None
            elif notice["type"] == "message_stream_complete":
                _require(succeeded and finished and not complete and notice["conversation_id"] == conversation)
                complete = True
            continue

        _require(frame.startswith(_DELTA) and not complete)
        delta = _object(frame[len(_DELTA):], max_body_bytes=_REPLY_LIMIT)
        _require(delta.keys() <= {"c", "p", "o", "v"})
        # The v1 encoding omits repeated paths and operations on subsequent events.
        path, operation = delta.get("p", path), delta.get("o", operation)
        payload = delta["v"]
        if (path, operation) == ("", "add"):
            _require(not active)
            message = payload["message"]
            if message["status"] == "finished_successfully":
                if _restore_echo(message, prompt, originals):
                    echo = index, payload["conversation_id"], _DELTA + json.dumps(delta, allow_nan=False, separators=(",", ":")).encode()
                    prompt = None
                continue
            content = message["content"]
            # Web renders this second copy ahead of content.parts. Discard its
            # initial state and updates together, never insert originals in it.
            _require(isinstance(message.get("metadata", {}), dict))
            message.get("metadata", {}).pop("model_dil_v2", None)
            _require(message["author"]["role"] == "assistant" and message["recipient"] == "all"
                     and message["status"] == "in_progress" and message["end_turn"] is None
                     and content["content_type"] == "text" and len(content["parts"]) == 1)
            conversation = payload["conversation_id"]
            _require(isinstance(conversation, str) and conversation and isinstance(content["parts"], list))
            _require(not request or request.get("conversation_id") in (None, conversation))
            _require(isinstance(message["id"], str) and message["id"])
            reply = conversation, message["id"]
            answer = content["parts"]
            _require(isinstance(answer[0], str))
            fragments.append(answer[0])
            active = True
        else:
            _require(active and not finished)
            _require(operation != "patch" or path == "")
            edits = payload if operation == "patch" else [{"p": path, "o": operation, "v": payload}]
            _require(isinstance(edits, list) and edits)
            keep = []
            for edit in edits:
                # Web removes transient metadata without a value. Drop edits
                # to the discarded renderer along with its initial state.
                if edit.keys() == {"p", "o"}:
                    key = edit["p"]
                    _require(edit["o"] == "remove" and isinstance(key, str)
                             and re.fullmatch(r"/message/metadata(?:/[A-Za-z0-9_-]+)+", key))
                    if key != rendered and not key.startswith(rendered + "/"):
                        keep.append(edit)
                    continue
                _require(edit.keys() == {"p", "o", "v"})
                key, op = edit["p"], edit["o"]
                if key == rendered or key.startswith(rendered + "/"):
                    _require(operation == "patch" and op == "append")
                    continue
                keep.append(edit)
                if key == "/message/content/parts/0":
                    _require(op == "append" and not finished and isinstance(edit["v"], str))
                    fragments.append(edit["v"])
                    if operation == "patch":
                        edit["v"] = ""
                    else:
                        delta["v"] = ""
                elif key == "/message/status":
                    _require(not succeeded and op == "replace" and edit["v"] == "finished_successfully")
                    succeeded = True
                elif key == "/message/end_turn":
                    _require(not finished and op == "replace" and edit["v"] is True)
                    finished = True
                else:
                    _require(op == "append" and (key == "/message/metadata" or key.startswith("/message/metadata/")))
                    if key == "/message/metadata":
                        _require(isinstance(edit["v"], dict))
                        edit["v"].pop("model_dil_v2", None)
            if operation == "patch":
                delta["v"] = keep
        updates[index] = delta
    _require(complete)
    # ChatGPT can split even the literal <escape> wrapper across events.
    # Validate the entire bounded template as plain text before releasing it.
    text = _ESCAPED_ALIAS.sub(r"\1", "".join(fragments))
    restored = decoder(text, final=True)
    if turn is not None:
        turn.reply = reply
    if decoder.sensitive:
        answer[0] = restored
        for index, delta in updates.items():
            frames[index] = _DELTA + json.dumps(delta, allow_nan=False, separators=(",", ":")).encode()
    elif echo is None:
        return body
    if echo is not None:
        _require(echo[1] == conversation)
        frames[echo[0]] = echo[2]
    result = b"\n\n".join(frames) + _END
    _require(len(result) <= _REPLY_LIMIT)
    return result


def _restore_text(body, originals, *, request=None, turn=None):
    """Restore a bounded text reply without substituting in metadata or tool calls."""
    _require(0 < len(body) <= _REPLY_LIMIT and body.endswith(_END))
    if body.startswith(b"event: delta_encoding"):
        return _restore_delta_v1(body, originals, request, turn)
    _require(turn is None or turn.originals)
    decoder = Restorer(originals, _REPLY_LIMIT)
    result = bytearray()
    first, *chunks, trailing = body[:-len(_END)].split(b"\n\n")
    prefix = b"event: message\ndata: "
    _require(not trailing and first.startswith(prefix) and chunks)
    opening = _object(first[len(prefix):], max_body_bytes=_REPLY_LIMIT)
    _exact(opening, {"message": {"author": {"role": "assistant"}, "recipient": "all",
                                 "content": {"content_type": "text", "parts": [""]}}})
    result.extend(first + b"\n\n")
    for chunk in chunks:
        _require(chunk.startswith(_DELTA))
        event = _object(chunk[len(_DELTA):], max_body_bytes=_REPLY_LIMIT)
        _require(event.keys() == {"p", "o", "v"} and event["p"] == "/message/content/parts/0"
                 and event["o"] == "append" and isinstance(event["v"], str))
        event["v"] = decoder(event["v"])
        result.extend(_DELTA + json.dumps(event).encode() + b"\n\n")
        _require(len(result) + len(_END) <= _REPLY_LIMIT)
    decoder("", True)
    return bytes(result) + _END


class Exchange(service.ExternalProcessorServicer):
    """One listener, one enrolled actor. Pending bindings live only in memory."""

    def __init__(self, gateway, credential, *, text_filter=False, restore_text=False):
        self.gateway = gateway
        self.credential = credential
        self.text_filter = text_filter or restore_text
        self.restore_text = restore_text
        self.nonce = secrets.token_hex(32)
        self._key = secrets.token_bytes(32)
        self._lock = threading.Lock()
        self._pending = {}
        self._replies = {}

    def _tag(self, *values):
        return hmac.digest(self._key, json.dumps(values, sort_keys=True, allow_nan=False).encode(), "sha256")

    def scope(self, headers):
        session = headers["authorization"]
        _require(session.startswith("Bearer ") and not session.startswith("Bearer ln_ai_") and session[7:].strip())
        _require(all(0 < len(headers[k]) <= 8192 for k in _IDENTITY & headers.keys()))
        return self._tag(*(headers.get(k) for k in sorted(_IDENTITY)))

    def expire(self):
        with self._lock:
            now = time.monotonic()
            self._pending = {k: v for k, v in self._pending.items() if v[0] > now}
            self._replies = {k: v for k, v in self._replies.items() if v[0] > now}

    def remember(self, stage, key, deadline, *facts):
        self.expire()
        digest = self._tag(stage, key)
        with self._lock:
            _require(time.monotonic() < deadline and len(self._pending) < 32 and digest not in self._pending)
            self._pending[digest] = (deadline, *facts)

    def consume(self, stage, key):
        with self._lock:
            item = self._pending.pop(self._tag(stage, key), None)
            _require(item and time.monotonic() < item[0])
            return item

    def check(self, path, *, value=None, file=None, text=False, turn=None):
        _require(re.fullmatch(r"/targets/[a-z-]+/browser/(inference|attachment|prepare)-check", path))
        kwargs = {"files": {"file": file}} if file else {"json": value}
        if isinstance(value, bytes):
            kwargs = {"content": value}
        request = httpx.Request("POST", self.gateway.base_url.join(path),
                                headers={MANAGED_HEADER: "Bearer " + self.credential}, **kwargs)
        if isinstance(value, bytes):
            request.headers["content-type"] = "application/json"
        if text:
            request.headers[_FILTER] = _VERSION if turn is None else _RESTORE_VERSION
            request.headers["accept-encoding"] = "identity"
        response = self.gateway.send(request, follow_redirects=False, stream=True)
        try:
            if response.status_code != 403 and (response.status_code != 200 or response.headers.get("x-lightnow-decision") != "allow"):
                raise httpx.TransportError("Missing inspection decision")
            _require(response.status_code == 200)
            if text:
                return _checked_body(response, value, turn)
        finally:
            response.close()

    def begin(self, owner, body, check):
        base, size = _upload(_object(body, max_body_bytes=4096))
        self.check(check, value=dict(action=CHATGPT_FILE_START, file_use=True, filename=base["file_name"]))
        return owner, base, size

    def issued(self, initial, reply):
        uid, url = _storage(reply)
        path = _PREFIX + secrets.token_hex(24)
        self.remember("put", path, time.monotonic() + 90, uid, url, *initial)
        return dict(status="success", file_id=uid, upload_url="https://chatgpt.com" + path)

    def transfer(self, path, body, check):
        deadline, uid, url, owner, base, size = self.consume("put", path)
        _require(type(body) is bytes and len(body) == size)
        mime = base["mime_type"]
        self.check(check, file=(base["file_name"], body, mime))
        dimensions = {}
        if mime == "image/png":
            _require(body[:8] == b"\x89PNG\r\n\x1a\n" and body[12:16] == b"IHDR")
            width, height = struct.unpack(">II", body[16:24])
            _require(width and height)
            dimensions = dict(width=width, height=height)
        else:
            _require(body.startswith(b"%PDF-"))
        _require(time.monotonic() < deadline)
        _write(httpx.Request("PUT", url, content=body, headers={
            "content-type": mime, "if-none-match": "*", "x-ms-blob-type": "BlockBlob",
        }))
        self.remember("process", uid, deadline, owner, base, size, dimensions)

    def process(self, owner, body):
        data = _object(body, max_body_bytes=4096)
        uid = data["file_id"]
        deadline, expected, base, size, dimensions = self.consume("process", uid)
        _require(hmac.compare_digest(expected, owner))
        _exact(data, dict(base, file_id=uid, index_for_retrieval=not dimensions,
                          metadata={"store_in_library": True, "is_project_thread": False}))
        return deadline, uid, owner, base, size, dimensions

    def completed(self, pending, reply):
        deadline, uid, owner, base, size, dimensions = pending
        library, label = _library(reply, uid, base["file_name"], base["mime_type"])
        _require(time.monotonic() < deadline)
        ref = dict(id=uid, library_file_id=library, name=label, size=size, mime_type=base["mime_type"],
                   source="local", **dimensions)
        self.remember("send", uid, time.monotonic() + 180, owner, self._tag(ref), dimensions)

    def prepare(self, body, check):
        # The composer speculates both before the write and after processing.
        # Neither a media type nor an upload ID is authority to use the file.
        data = _object(body, max_body_bytes=MAX_BODY_BYTES)
        _require("attachment_mime_types" not in data and "prepare_image_upload_ids" not in data)
        return self.check(check, value=body, text=self.text_filter)

    def authorize(self, headers, body, check, *, turn=None):
        data = _object(body, max_body_bytes=MAX_BODY_BYTES)
        _require(data.get("action") == "next")
        items = data.get("messages")
        _require(isinstance(items, list) and len(items) == 1)
        message = items[0]
        meta = message.get("metadata") or {}
        if not meta.get("attachments"):
            return self.check(check, value=body, text=self.text_filter, turn=turn)
        # A file is always authorized as a bound file projection. A text
        # response must never grant file access or rewrite that projection.
        _require(not self.text_filter or (self.restore_text and turn is not None))
        _require(len(body) <= _MAX_MESSAGE and isinstance(meta["attachments"], list))
        ref, = meta.pop("attachments")
        uid = ref["id"]
        deadline, owner, expected, dimensions = self.consume("send", uid)
        _require(hmac.compare_digest(self.scope(headers), owner) and hmac.compare_digest(self._tag(ref), expected))
        content = message["content"]
        prompt = content["parts"][-1]
        _require(isinstance(prompt, str) and prompt.strip())
        text = {"content_type": "text", "parts": [prompt]}
        if dimensions:
            pointer = dict(content_type="image_asset_pointer", asset_pointer="sediment://" + uid,
                           size_bytes=ref["size"], **dimensions)
            _exact(content, {"content_type": "multimodal_text", "parts": [pointer, prompt]})
            message["content"] = text
        else:
            _exact(content, text)
        projected = json.dumps(data, allow_nan=False)
        _require(uid not in projected and ref["library_file_id"] not in projected)
        self.check(check, value=dict(action=CHATGPT_FILE_SEND, file_use=True, message=data))
        _require(time.monotonic() < deadline)

    def _reply(self, requests, context, check, original, checked, turn):
        head = _part(requests, context, "response_headers")
        request = _object(checked or original, max_body_bytes=MAX_BODY_BYTES)
        # Bind the continuation to the authenticated browser, current Registry
        # context and exact preceding assistant message. Never look up by alias.
        self.expire()
        previous = None
        if turn.binding and request.get("conversation_id") and request.get("parent_message_id"):
            key = self._tag(turn.actor, turn.binding, request["conversation_id"], request["parent_message_id"])
            with self._lock:
                previous = self._replies.pop(key, None)
        if not turn.originals and not previous:
            # No local text to release. Preserve the provider response, including
            # upload replies, provider errors and bodies above the restore limit.
            yield messages.ProcessingResponse(response_headers={})
            if not head.end_of_stream:
                _part(requests, context, "response_body")
                yield messages.ProcessingResponse(response_body={})
            return
        headers = _headers(head, {":status", "content-type", "content-encoding", "content-length", "trailer"})
        _require(headers[":status"] == "200" and not head.end_of_stream)
        _require(headers["content-type"].lower() in ("text/event-stream", "text/event-stream; charset=utf-8"))
        _require(headers.get("content-encoding", "identity") == "identity" and "trailer" not in headers)
        if "content-length" in headers:
            _require(0 < int(headers["content-length"]) <= _REPLY_LIMIT)
        yield messages.ProcessingResponse(response_headers={})
        part = _part(requests, context, "response_body")
        _require(part.end_of_stream and 0 < len(part.body) <= _REPLY_LIMIT)
        _require(headers.get("content-length", str(len(part.body))) == str(len(part.body)))
        fresh = Turn()
        try:
            approved = self.check(check, value=original, text=True, turn=fresh)
            _require(context.is_active() and turn.binding and turn.binding == fresh.binding)
            if checked is None:
                _require(approved is None)
            else:
                _require(approved and _projection(checked, turn) == _projection(approved, fresh))
            # Do not extend the lifetime on a follow-up. Cap both the number
            # of conversations and the amount of plaintext per conversation.
            deadline, prior = previous or (time.monotonic() + 180, {})
            _require(not prior.keys() & turn.originals.keys())
            originals = prior | turn.originals
            _require(len(originals) <= 128 and sum(len(s.encode()) for s in originals.values()) <= _REPLY_LIMIT)
            body = _restore_text(part.body, originals, request=request, turn=turn)
            _require(context.is_active() and time.monotonic() < deadline)
            if turn.reply:
                key = self._tag(turn.actor, turn.binding, *turn.reply)
                with self._lock:
                    if len(self._replies) >= 8:
                        self._replies.pop(next(iter(self._replies)))
                    self._replies[key] = deadline, originals
            yield _immediate(200, body, media=b"text/event-stream")
        finally:
            fresh.originals.clear()

    def Process(self, requests, context):  # noqa: N802
        turn = None
        try:
            meta = _unique(context.invocation_metadata())
            _require(hmac.compare_digest(meta["x-local-proof"], self.nonce))
            step, check = meta["x-local-step"], meta["x-local-check"]
            _require(step in ("begin", "put", "process", "send", "prepare"))
            head = _part(requests, context, "request_headers")
            h = _headers(head, _IDENTITY | {":path", "origin", "sec-fetch-site", "content-type",
                                           "content-encoding", "upgrade", "trailer", _FILTER})
            _require(not head.end_of_stream and not {"content-encoding", "upgrade", "trailer", _FILTER}.intersection(h))
            _require(h["origin"] == "https://chatgpt.com" and h["sec-fetch-site"] == "same-origin")
            if step != "put":
                _require(h["content-type"] == "application/json")
                owner = self.scope(h)
            yield messages.ProcessingResponse(request_headers={})
            request = _part(requests, context, "request_body")
            _require(request.end_of_stream)
            if step == "put":
                self.transfer(h[":path"], request.body, check)
                yield _immediate(201)
                return
            if step in ("send", "prepare"):
                if step == "send" and self.restore_text:
                    turn = Turn(actor=owner.hex())
                changed = (self.prepare(request.body, check) if step == "prepare"
                           else self.authorize(h, request.body, check, turn=turn))
                reply = messages.ProcessingResponse(request_body={})
                if changed is not None:
                    reply.request_body.response.body_mutation.body = changed
                    length = reply.request_body.response.header_mutation.set_headers.add()
                    length.header.key = "content-length"
                    length.header.raw_value = str(len(changed)).encode("ascii")
                    length.append_action = HeaderValueOption.OVERWRITE_IF_EXISTS_OR_ADD
                yield reply
                if turn is not None:
                    yield from self._reply(requests, context, check, request.body, changed, turn)
                return
            pending = (self.begin(owner, request.body, check) if step == "begin"
                       else self.process(owner, request.body))
            yield messages.ProcessingResponse(request_body={})
            head = _part(requests, context, "response_headers")
            headers = _headers(head, {":status", "content-type", "content-encoding", "content-length", "trailer"})
            _require(headers.pop(":status") == "200" and not head.end_of_stream)
            _require(headers.get("content-encoding", "identity") == "identity" and "trailer" not in headers)
            limit = 16384 if step == "begin" else _MAX_MESSAGE
            if "content-length" in headers:
                _require(0 < int(headers["content-length"]) <= limit)
            yield messages.ProcessingResponse(response_headers={})
            part = _part(requests, context, "response_body")
            _require(part.end_of_stream and len(part.body) <= limit)
            _require(headers.get("content-length", str(len(part.body))) == str(len(part.body)))
            reply = httpx.Response(200, headers=headers, content=part.body)
            if step == "begin":
                yield _immediate(200, json.dumps(self.issued(pending, reply)).encode())
            else:
                self.completed(pending, reply)
                yield messages.ProcessingResponse(response_body={})
        except httpx.HTTPError:
            yield _immediate(503)
        except Exception:
            yield _immediate(403)
        finally:
            if turn is not None:
                turn.originals.clear()


def _immediate(code, body=b"", *, media=b"application/json"):
    if code == 403:
        body = b'{"error":"LightNow could not verify this exchange. Try again."}'
    if code == 503:
        body = b'{"error":"LightNow could not complete verification. Please try again."}'
    return messages.ProcessingResponse(immediate_response={
        "status": {"code": code}, "body": body, "headers": {"set_headers": [
            {"header": {"key": "content-type", "raw_value": media}},
            {"header": {"key": "cache-control", "raw_value": b"no-store"}},
        ]},
    })


@asynccontextmanager
async def exchange_listener(origin, credential, *, restore_text=False):
    with httpx.Client(base_url=origin, trust_env=False, timeout=22) as gateway:
        store = Exchange(gateway, credential, restore_text=True) if restore_text else Exchange(gateway, credential)

        async def purge():
            while True:
                await asyncio.sleep(5)
                store.expire()

        with processor(store) as port:
            task = asyncio.create_task(purge())
            try:
                yield port, None, store.nonce
            finally:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
