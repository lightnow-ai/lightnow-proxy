"""One device listener's ephemeral binding between a TLS upload and its next send."""

import asyncio
import hmac
import json
import re
import secrets
import threading
import time
import zlib
from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager, contextmanager, suppress

import grpc
import h11
import httpx
from envoy.service.ext_proc.v3 import external_processor_pb2 as messages
from envoy.service.ext_proc.v3 import external_processor_pb2_grpc as service
from google.protobuf.empty_pb2 import Empty
from google.protobuf.unknown_fields import UnknownFieldSet
from python_multipart.multipart import create_form_parser

from . import browser_attachment_pb2 as wire
from .transport_contract import MANAGED_HEADER, MAX_BODY_BYTES

_ID = re.compile(r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}")
_MAX_REPLY = 512 * 1024
_MAX_ACTION = 1024 * 1024
_PROOF = "x-local-proof"


def _require(ok):
    if not ok:
        raise ValueError("Unverified browser attachment")


def _bounded_gzip(body, limit):
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = decoder.decompress(body, limit + 1)
    except zlib.error:
        raise ValueError("Invalid compressed body") from None
    _require(decoder.eof and not decoder.unused_data and len(body) <= limit)
    return body


def _unique(items):
    result = {}
    for key, value in items:
        _require(key not in result)
        result[key] = value
    return result


def _headers(message, wanted):
    entries = message.headers.headers
    _require(len(entries) <= 128)
    size = 0
    selected = []
    for entry in entries:
        name = entry.key.lower()
        value = entry.raw_value.decode("latin1") if entry.raw_value else entry.value
        size += len(name) + len(value)
        _require(size <= 32768)
        if name in wanted:
            selected.append((name, value))
    return _unique(selected)


def _bindings(old, text, lengths):
    from .text_restoration import TOKEN

    # Repeated separators and adjacent aliases make substring searches ambiguous.
    # Walk both strings once and verify every literal and every removed span.
    _require("P2_" not in old and isinstance(lengths, dict))
    bindings = {}
    start = cursor = 0
    for match in TOKEN.finditer(text):
        literal = text[start:match.start()]
        _require(old.startswith(literal, cursor))
        cursor += len(literal)
        alias = match[0]
        size = lengths.get(alias)
        _require(type(size) is int and 0 < size <= len(old) - cursor)
        value = old[cursor:cursor + size]
        _require(bindings.setdefault(alias, value) == value)
        cursor += size
        start = match.end()
    _require(bindings and bindings.keys() == lengths.keys() and old[cursor:] == text[start:])
    return bindings


def _part(requests, context, name):
    request = next(requests)
    _require(context.is_active() and request.WhichOneof("request") == name)
    return getattr(request, name)


def _reply_length(message):
    headers = _headers(message, {":status", "content-type", "content-encoding", "content-length",
                                 "transfer-encoding", "trailer"})
    _require(headers[":status"] in ("200", "201"))
    _require(headers["content-type"].partition(";")[0].strip().lower() == "application/json")
    _require(headers.get("content-encoding", "identity") == "identity" and "trailer" not in headers)
    if "content-length" in headers:
        value = headers["content-length"]
        _require("transfer-encoding" not in headers and re.fullmatch("[0-9]{1,9}", value))
        _require(0 < int(value) <= _MAX_REPLY)
        return int(value)
    _require(headers.get("transfer-encoding", "chunked") == "chunked")
    return None


def _upload_metadata(body, media):
    # The hosted multipart validator owns allowed fields, formats and inspection.
    # Only correlate the single submitted part. Never spool it to a temp file.
    _require(0 < len(body) <= MAX_BODY_BYTES and media.startswith("multipart/form-data;"))
    files = []

    def record(part):
        try:
            _require(part.in_memory and part.field_name == b"file" and part.file_name and part.size)
            files.append((part.file_name.decode("utf-8"), part.size, part.content_type))
        finally:
            part.close()

    parser = create_form_parser({"Content-Type": media.encode("latin1")}, None, record,
                                {"MAX_BODY_SIZE": MAX_BODY_BYTES, "MAX_MEMORY_FILE_SIZE": MAX_BODY_BYTES})
    parser.write(body)
    parser.finalize()
    _require(len(files) == 1)
    return files[0]


class Attachments(service.ExternalProcessorServicer):
    """No long-lived bytes, names, provider IDs or cookies. One store per grant."""

    def __init__(self):
        self.nonce = secrets.token_hex(32)
        self._key = secrets.token_bytes(32)
        self._pending = {}
        self._lock = threading.Lock()

    def _tag(self, *fields):
        return hmac.digest(self._key, json.dumps(fields).encode(), "sha256")

    def scope(self, cookie):
        pairs = (item.strip().partition("=") for item in cookie.split(";"))
        selected = _unique((k, v) for k, _, v in pairs if k in {"sessionKey", "lastActiveOrg"})
        _require(0 < len(selected["sessionKey"]) < 8192 and _ID.fullmatch(selected["lastActiveOrg"]))
        return self._tag(selected["sessionKey"], selected["lastActiveOrg"])

    def remember(self, scope, meta, body):
        _require(0 < len(body) <= _MAX_REPLY)
        value = json.loads(body.decode("utf-8"), object_pairs_hook=_unique)
        _require(isinstance(value, dict))
        names = [value[k] for k in ("file_name", "filename", "name") if k in value]
        _require(names and all(name == meta[0] for name in names))
        _require(type(value["size_bytes"]) is int and (value["size_bytes"], value["media_type"]) == meta[1:])
        _require(_ID.fullmatch(value["uuid"]) and value["uuid"] == value["file_uuid"])
        key = self._tag(value["uuid"])
        with self._lock:
            now = time.monotonic()
            self._pending = {k: v for k, v in self._pending.items() if v[0] > now}
            _require(len(self._pending) < 64 and key not in self._pending)
            self._pending[key] = (now + 180, scope, self._tag(*meta))

    def project(self, cookie, body, encoding):
        """Remove verified file IDs from the check copy only. Retain the file-use bit."""
        _require(encoding in ("gzip", "identity") and len(body) <= _MAX_ACTION)
        if encoding == "gzip":
            body = _bounded_gzip(body, _MAX_ACTION)
        action = wire.Action.FromString(body)
        _require(len(action.send) + len(action.warm) <= 1)
        if action.warm:
            # Claude can prewarm an intended send carrying the same references.
            # Only the actual send can use a grant or reach the hosted file check.
            intended = action.warm[0].intended_send
            _require(len(intended) <= 1 and not any(item.files for item in intended))
        if not action.send:
            return body
        submission = wire.Submission.FromString(action.send[0])
        flags = [(f.wire_type, f.data) for f in UnknownFieldSet(submission) if f.field_number == 63]
        if not submission.files:
            _require(not flags)
            return body
        _require(flags == [(0, 1)] and len(submission.files) <= 20)
        scope = self.scope(cookie)
        wanted = {}
        for raw in submission.files:
            fields = sorted((f.field_number, f.wire_type) for f in UnknownFieldSet(Empty.FromString(raw)))
            _require(fields == [(1, 2), (2, 2), (3, 0), (4, 2)])
            ref = wire.Reference.FromString(raw)
            key = self._tag(ref.id)
            _require(key not in wanted)
            wanted[key] = self._tag(ref.name, ref.size, ref.media)
        with self._lock:
            now = time.monotonic()
            for key, metadata in wanted.items():
                expiry, owner, expected = self._pending[key]
                _require(expiry > now and hmac.compare_digest(scope, owner) and hmac.compare_digest(metadata, expected))
            for key in wanted:
                del self._pending[key]
        submission.ClearField("files")
        action.send[0] = submission.SerializeToString()
        return action.SerializeToString()

    def Process(self, requests, context):  # noqa: N802
        try:
            _require(hmac.compare_digest(_unique(context.invocation_metadata())[_PROOF], self.nonce))
            for phase in ("request_headers", "request_body", "response_headers", "response_body"):
                request = next(requests)
                _require(context.is_active() and request.WhichOneof("request") == phase)
                part = getattr(request, phase)
                if phase == "request_headers":
                    headers = _headers(part, {"cookie", "content-type"})
                    scope = self.scope(headers["cookie"])
                    media = headers["content-type"]
                    del headers
                elif phase == "request_body":
                    _require(part.end_of_stream)
                    meta = _upload_metadata(part.body, media)
                elif phase == "response_headers":
                    length = _reply_length(part)
                else:
                    _require(part.end_of_stream and (length is None or length == len(part.body)))
                    self.remember(scope, meta, part.body)
                del part, request
                yield messages.ProcessingResponse(**{phase: {}})
        except Exception:
            yield messages.ProcessingResponse(immediate_response={
                "status": {"code": 403}, "body": b"LightNow could not verify the upload. Attach the file again."
            })


async def _read_check(reader, nonce):
    connection = h11.Connection(h11.SERVER, max_incomplete_event_size=32768)
    body = bytearray()
    while True:
        event = connection.next_event()
        if event is h11.NEED_DATA:
            connection.receive_data(await reader.read(65536))
        elif isinstance(event, h11.Request):
            headers = _unique(event.headers)
            _require(hmac.compare_digest(headers[_PROOF.encode()], nonce.encode()))
            # Only the signed route selects the check path. Never proxy an arbitrary URL.
            _require(event.method == b"POST" and re.fullmatch(rb"/targets/[a-z-]+/browser/action-check", event.target))
            _require(headers[b"x-envoy-auth-partial-body"] == b"false" and headers[b"content-type"] == b"application/proto")
            _require(not {b"trailer", b"upgrade", b"authorization", MANAGED_HEADER.encode()}.intersection(headers))
            path = event.target.decode("ascii")
        elif isinstance(event, h11.Data):
            body.extend(event.data)
            _require(len(body) <= _MAX_ACTION)
        elif isinstance(event, h11.EndOfMessage):
            _require(not event.headers)
            return path, headers, bytes(body)
        else:
            raise ValueError("Incomplete browser check")


async def _gate(reader, writer, store, client, credential):
    status = 403
    reply = b'{"code":"permission_denied","message":"LightNow could not verify this attachment. Remove it and attach it again."}'
    try:
        async with asyncio.timeout(28):
            path, headers, body = await _read_check(reader, store.nonce)
            check = store.project(headers[b"cookie"].decode("latin1"), body,
                                  headers.get(b"content-encoding", b"identity").decode("ascii"))
            # A fresh request carries no provider identity or browser cookies.
            request = httpx.Request("POST", client.base_url.join(path), content=check,
                                    headers={"content-type": "application/proto", MANAGED_HEADER: "Bearer " + credential})
            result = await client.send(request)
            if result.status_code == 200 and result.headers.get("x-lightnow-decision") == "allow":
                status, reply = 200, b""
            elif result.status_code in {401, 403, 413, 422, 503} and len(result.content) <= 8192:
                status, reply = result.status_code, result.content
            else:
                status = 503
    except (TimeoutError, httpx.HTTPError):
        status = 503
    except Exception:
        pass  # No exception details, credentials or input in the response/logs.
    finally:
        if status == 503 and reply.startswith(b'{"code":"permission_denied"'):
            reply = b'{"code":"unavailable","message":"LightNow could not check this message. Try again."}'
        decision = b"x-lightnow-decision: allow\r\n" if status == 200 else b""
        writer.write(f"HTTP/1.1 {status} Response\r\nConnection: close\r\nCache-Control: no-store\r\n"
                     f"Content-Type: application/json\r\nContent-Length: {len(reply)}\r\n".encode() + decision + b"\r\n" + reply)
        with suppress(OSError):
            await writer.drain()
        writer.close()


@asynccontextmanager
async def attachment_listener(origin, credential):
    """Bind the two reviewed routes before starting the kernel. Stop it first."""
    store = Attachments()
    active = set()

    def connected(reader, writer):
        if len(active) >= 16:
            writer.close()
            return
        task = asyncio.create_task(_gate(reader, writer, store, client, credential))
        active.add(task)
        task.add_done_callback(active.discard)

    async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=25) as client:
        with processor(store) as port:
            async with await asyncio.start_server(connected, "127.0.0.1", 0) as listener:
                try:
                    yield port, listener.sockets[0].getsockname()[1], store.nonce
                finally:
                    listener.close()
                    for task in tuple(active):
                        task.cancel()
                    await asyncio.gather(*active, return_exceptions=True)


@contextmanager
def processor(store):
    """The processor must outlive the kernel that holds its loopback binding."""
    with ThreadPoolExecutor(max_workers=4) as executor:
        rpc = grpc.server(executor, maximum_concurrent_rpcs=4, options=[
            ("grpc.max_receive_message_length", MAX_BODY_BYTES + 65536),
        ])
        service.add_ExternalProcessorServicer_to_server(store, rpc)
        port = rpc.add_insecure_port("127.0.0.1:0")
        _require(port)
        rpc.start()
        try:
            yield port
        finally:
            rpc.stop(0).wait()
