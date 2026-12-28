"""One device grant. The Action request and its Timeline may arrive in either order."""

import asyncio
import gzip
import hmac
import json
import re
import time
from contextlib import asynccontextmanager, closing
from dataclasses import dataclass

import httpx
from envoy.config.core.v3.base_pb2 import HeaderValueOption

from . import claude_timeline_pb2 as wire
from .browser_attachments import (
    Attachments, _bindings, _bounded_gzip, _headers, _MAX_ACTION, _part, _require, _unique, messages, processor,
)
from .claude_timeline import Timeline, TimelineEvents
from .transport_contract import MANAGED_HEADER, MAX_BODY_BYTES

_FILTER = "x-lightnow-text-filter"
_VERSION = "claude-v1"
_MAX_TIMELINE_REQUEST = 16 * 1024


@dataclass(eq=False)
class _Turn:
    expires: float
    originals: dict[str, str]
    user: bytes
    scope: bytes
    parent: bytes | None
    prompt_tag: bytes | None
    previous: "_Turn | None" = None


class ClaudeExchange(Attachments):
    def __init__(self, gateway, credential):
        super().__init__()
        self.gateway = gateway
        self.credential = credential
        self.turns = {}

    def expire(self):
        with self._lock:
            now = time.monotonic()
            for key, turn in list(self.turns.items()):
                if turn.expires <= now:
                    del self.turns[key]
                elif turn.previous and turn.previous.expires <= now:
                    turn.previous = None

    def lookup(self, owner, conversation, message, parent):
        key = self._tag(owner.hex(), conversation, message)
        with self._lock:
            now = time.monotonic()
            turn = self.turns.get(key)
            if not turn or turn.expires <= now:
                return None
            if not parent:
                return turn.originals if key == turn.user else None
            if key == turn.user or turn.user != self._tag(owner.hex(), conversation, parent):
                return None
            # Only follow previously inspected sends. Siblings, later turns and
            # expired originals must never be available to this answer.
            bindings = {}
            while turn and turn.expires > now:
                for alias, value in turn.originals.items():
                    _require(bindings.setdefault(alias, value) == value)
                turn = turn.previous
            return bindings or None

    def _remember(self, owner, conversation, slot, originals):
        scope = self._tag(owner.hex(), conversation)
        key = self._tag(owner.hex(), conversation, slot.assistant_message)
        echo = self._tag(owner.hex(), conversation, slot.message)
        parent = self._tag(owner.hex(), conversation, slot.parent) if slot.parent else None
        # Bind an echo to the filtered send without retaining the prompt.
        prompt_tag = self._tag(slot.text) if originals and "{" in slot.text else None
        self.expire()
        with self._lock:
            if not originals and not any(t.scope == scope and t.originals for t in self.turns.values()):
                return
            _require(len(self.turns) <= 62 and key != echo and key not in self.turns and echo not in self.turns)
            self.turns[key] = self.turns[echo] = _Turn(
                time.monotonic() + 300, originals, echo, scope, parent, prompt_tag
            )

    def matches_echo(self, owner, conversation, message, text):
        key = self._tag(owner.hex(), conversation, message)
        with self._lock:
            turn = self.turns.get(key)
            return bool(turn and turn.user == key and turn.expires > time.monotonic()
                        and turn.prompt_tag and hmac.compare_digest(turn.prompt_tag, self._tag(text)))

    def link(self, owner, conversation, message, parent):
        # Chrome normally supplies the parent only in the user echo. Never
        # infer it from recency, or allow a replay to reparent a known turn.
        echo = self._tag(owner.hex(), conversation, message)
        key = self._tag(owner.hex(), conversation, parent)
        with self._lock:
            turn = self.turns.get(echo)
            if not turn or turn.user != echo:
                return
            if turn.parent is None:
                turn.parent = key
            previous = self.turns.get(key)
            if (turn.parent == key and previous and previous.user != key
                    and time.monotonic() < previous.expires < turn.expires):
                turn.previous = previous

    def action(self, owner, cookie, body, encoding, path):
        _require(re.fullmatch(r"/targets/[a-z-]+/browser/action-check", path))
        plain = _bounded_gzip(body, _MAX_ACTION) if encoding == "gzip" else body
        check = self.project(cookie, plain, "identity")
        # A file projection has consumed the verified upload references. Keep
        # the existing file authority. Never request a text-only verdict for it.
        text = check == plain
        headers = {MANAGED_HEADER: "Bearer " + self.credential, "content-type": "application/proto",
                   "accept-encoding": "identity"}
        if text:
            headers[_FILTER] = _VERSION
        request = httpx.Request("POST", self.gateway.base_url.join(path),
                                content=check, headers=headers)
        with closing(self.gateway.send(request, follow_redirects=False, stream=True)) as response:
            if response.status_code in (401, 403, 413, 422, 503):
                # Preserve the hosted Connect error and decision reference.
                reason = bytearray()
                for chunk in response.iter_bytes():
                    _require(len(reason) + len(chunk) <= 8192)
                    reason.extend(chunk)
                error = json.loads(reason.decode("utf-8"), object_pairs_hook=_unique)
                _require(error.keys() == {"code", "message"} and all(isinstance(v, str) for v in error.values()))
                return messages.ProcessingResponse(immediate_response={
                    "status": {"code": response.status_code}, "body": bytes(reason), "headers": {"set_headers": [
                        {"header": {"key": "content-type", "raw_value": b"application/json"}},
                        {"header": {"key": "cache-control", "raw_value": b"no-store"}},
                    ]}})
            if response.status_code != 200:
                raise httpx.TransportError("Missing inspection decision")
            _require(response.headers.get("x-lightnow-decision") == "allow")
            if not text:
                return None
            _require(response.headers.get(_FILTER) == _VERSION and
                     response.headers.get("content-type") == "application/json" and
                     response.headers.get("content-encoding", "identity") == "identity")
            raw = bytearray()
            for chunk in response.iter_bytes():
                _require(len(raw) + len(chunk) <= MAX_BODY_BYTES)
                raw.extend(chunk)
            result = json.loads(raw.decode("utf-8"), object_pairs_hook=_unique)
        # Only parse the exact accepted bytes after the service's closed schema check.
        action = wire.Action.FromString(plain)
        send = action.HasField("send")
        slot = action.send if send else action.warm.intended_send
        if result is None:
            _require(not send and not slot.text)
            return None
        _require(result.keys() == {"payload", "lengths", "binding"} and
                 re.fullmatch("[0-9a-f]{64}", result["binding"]) and result["payload"].keys() == {"prompt"})
        prompt = result["payload"]["prompt"]
        if prompt == slot.text:
            _require(result["lengths"] == {} and "P2_" not in prompt)
            if send:
                self._remember(owner, action.header.conversation, slot, {})
            return None
        originals = _bindings(slot.text, prompt, result["lengths"])
        slot.text = prompt
        changed = action.SerializeToString()
        _require(len(changed) <= _MAX_ACTION)
        if encoding == "gzip":
            changed = gzip.compress(changed)
            _require(len(changed) <= _MAX_ACTION)
        if send:
            self._remember(owner, action.header.conversation, slot, originals)
        return changed

    def Process(self, requests, context):  # noqa: N802
        try:
            meta = _unique(context.invocation_metadata())
            _require(hmac.compare_digest(meta["x-local-proof"], self.nonce))
            if "x-local-step" not in meta:
                yield from super().Process(requests, context)
                return
            step = meta["x-local-step"]
            _require(step in ("action", "timeline"))
            head = _part(requests, context, "request_headers")
            h = _headers(head, {"cookie", "content-type", "content-encoding", "connect-content-encoding",
                                "upgrade", "trailer", _FILTER})
            _require(not head.end_of_stream and not {"upgrade", "trailer", _FILTER}.intersection(h))
            owner = self.scope(h["cookie"])
            encoding = h.get("content-encoding", "identity")
            _require(encoding in ("identity", "gzip"))
            yield messages.ProcessingResponse(request_headers={})
            req = _part(requests, context, "request_body")
            _require(req.end_of_stream)
            reply = messages.ProcessingResponse(request_body={})
            if step == "action":
                _require(h["content-type"] == "application/proto" and len(req.body) <= _MAX_ACTION)
                changed = self.action(owner, h["cookie"], req.body, encoding, meta["x-local-check"])
                if isinstance(changed, messages.ProcessingResponse):
                    yield changed
                    return
                if changed is not None:
                    reply.request_body.response.body_mutation.body = changed
                    length = reply.request_body.response.header_mutation.set_headers.add()
                    length.header.key = "content-length"
                    length.header.raw_value = str(len(changed)).encode("ascii")
                    length.append_action = HeaderValueOption.OVERWRITE_IF_EXISTS_OR_ADD
                yield reply
                return
            # Timeline already has a separate, authenticated bootstrap check.
            data = _bounded_gzip(req.body, _MAX_TIMELINE_REQUEST) if encoding == "gzip" else req.body
            _require(h["content-type"] == "application/connect+proto" and 5 < len(data) <= _MAX_TIMELINE_REQUEST
                     and data[0] in (0, 1) and int.from_bytes(data[1:5], "big") == len(data) - 5)
            frame = _bounded_gzip(data[5:], _MAX_TIMELINE_REQUEST) if data[0] else data[5:]
            conversation = wire.TimelineRequest.FromString(frame).conversation
            _require(conversation)
            del h, head, req
            yield reply
            response = _part(requests, context, "response_headers")
            headers = _headers(response, {":status", "content-type", "connect-content-encoding", "content-encoding"})
            _require(headers[":status"] == "200" and headers["content-type"] in ("application/connect+proto", "text/event-stream")
                     and headers.get("content-encoding", "identity") == "identity"
                     and headers.get("connect-content-encoding", "identity") in ("identity", "gzip"))
            timeline = Timeline(conversation, lambda assistant, parent: self.lookup(owner, conversation, assistant, parent),
                                headers.get("connect-content-encoding") == "gzip",
                                lambda user, parent: self.link(owner, conversation, user, parent),
                                lambda user, text: self.matches_echo(owner, conversation, user, text))
            reply = messages.ProcessingResponse(response_headers={"response": {"header_mutation": {
                "remove_headers": ["content-length"]}}})
            if headers["content-type"] == "text/event-stream":
                timeline = TimelineEvents(timeline)
                media = reply.response_headers.response.header_mutation.set_headers.add()
                media.header.key = "content-type"
                media.header.raw_value = b"application/connect+proto"
                media.append_action = HeaderValueOption.OVERWRITE_IF_EXISTS_OR_ADD
            yield reply
            for event in requests:
                _require(context.is_active() and event.WhichOneof("request") == "response_body")
                part = event.response_body
                content = timeline.feed(part.body, part.end_of_stream)
                yield messages.ProcessingResponse(response_body={"response": {"body_mutation": {
                    "streamed_response": {"body": content, "end_of_stream": part.end_of_stream}}}})
                if part.end_of_stream:
                    return
            return
        except httpx.HTTPError:
            status = 503
        except Exception:
            status = 403
        yield messages.ProcessingResponse(immediate_response={
            "status": {"code": status}, "body": (b'{"code":"permission_denied","message":"LightNow blocked this request."}'
                if status == 403 else b'{"code":"unavailable","message":"LightNow could not check this message."}')})


@asynccontextmanager
async def exchange_listener(origin, credential):
    with httpx.Client(base_url=origin, trust_env=False, timeout=22) as gateway:
        store = ClaudeExchange(gateway, credential)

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
