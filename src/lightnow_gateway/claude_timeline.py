"""Restore Claude Web turns in the local, long-lived Connect stream."""

import base64
import gzip
import struct
from collections.abc import Callable

from .browser_attachments import _bounded_gzip
from .claude_timeline_pb2 import TimelineResponse
from .text_restoration import Restorer

_HEADER = struct.Struct(">BI")
_MAX_FRAME = 1024 * 1024
_MAX_EVENT_DATA = 65536
_MAX_TEXT = 65536
_MAX_BINDINGS = 1024


class Timeline:
    """The stream can predate the action. Resolve each turn against the live session."""

    def __init__(self, conversation: str, lookup: Callable[[str, str], dict[str, str] | None], gzip_allowed: bool,
                 link: Callable[[str, str], None] | None = None,
                 matches_echo: Callable[[str, str], bool] | None = None):
        self.conversation = conversation
        self.lookup = lookup
        self.link = link
        self.matches_echo = matches_echo
        self.gzip_allowed = gzip_allowed
        self.messages = {}
        self.groups = {}
        self.blocks = {}
        self.buffer = bytearray()
        self.ended = False

    def _update(self, update):
        if update.conversation.id and update.conversation.id != self.conversation:
            raise ValueError("Unexpected Claude conversation")
        for table, deleted in ((self.messages, update.deleted_messages), (self.groups, update.deleted_groups),
                               (self.blocks, update.deleted_blocks)):
            if update.replace_all:
                table.clear()
            for key in deleted:
                table.pop(key, None)

        # Only retain the subset backed by local sends. Never keep chat history.
        # A snapshot can list the assistant before the corresponding user.
        if self.link:
            for msg in update.messages:
                if (msg.role == 1 and msg.conversation == self.conversation
                        and 0 < len(msg.id) <= 128 and len(msg.parent) <= 128):
                    self.link(msg.id, msg.parent)
        for msg in update.messages:
            self.messages.pop(msg.id, None)
            if msg.conversation != self.conversation or not 0 < len(msg.id) <= 128:
                continue
            if msg.role == 1 and self.lookup(msg.id, ""):
                self.messages[msg.id] = ""
            elif (msg.role == 2 and 0 < len(msg.parent) <= 128 and msg.id != msg.parent
                  and self.lookup(msg.id, msg.parent)):
                self.messages[msg.id] = msg.parent
        for group in update.groups:
            self.groups.pop(group.id, None)
            if 0 < len(group.id) <= 128 and group.message in self.messages:
                self.groups[group.id] = group.message
        # Discard descendants too, even if a later update reuses the same ID.
        self.groups = {k: v for k, v in self.groups.items() if v in self.messages}
        self.blocks = {k: v for k, v in self.blocks.items() if self.groups.get(v[0]) == v[1]}
        changed = False
        remaining = _MAX_FRAME
        for block in update.blocks:
            self.blocks.pop(block.id, None)
            message = self.groups.get(block.group)
            if (message not in self.messages or not 0 < len(block.id) <= 128 or block.signature or block.command_output
                    or any(block.HasField(k) for k in ("thinking", "tool_display", "tool_input", "tool_use_id"))):
                continue
            # A snapshot replaces the block, including the decoder's pending prefix.
            restore = Restorer({}, _MAX_TEXT)
            changed |= self._text(block, "text", message, restore, block.complete)
            remaining -= len(block.text.encode())
            if remaining < 0:
                raise ValueError("Oversized Claude response")
            if not block.complete:
                self.blocks[block.id] = (block.group, message, restore)
        if max(len(self.messages), len(self.groups), len(self.blocks)) > _MAX_BINDINGS:
            raise ValueError("Too many active Claude bindings")
        return changed

    def _text(self, part, field, message, restore, final):
        originals = self.lookup(message, self.messages[message])
        if not originals:
            return False
        restore.originals = originals
        try:
            text = getattr(part, field)
            verified_echo = (final and not self.messages[message] and "{" in text
                             and self.matches_echo is not None and self.matches_echo(message, text))
            restored = restore(text, final, verified_echo=verified_echo)
            if text == restored:
                return False
            setattr(part, field, restored)
            return True
        finally:
            # Do not extend the local mapping lifetime to the stream lifetime.
            restore.originals = {}

    def _event(self, event):
        if event.HasField("update"):
            return self._update(event.update)
        append = event.append
        binding = self.blocks.get(append.block)
        if not binding or append.hidden or not append.HasField("delta"):
            return False
        _, message, restore = binding
        return self._text(append, "delta", message, restore, False)

    def feed(self, chunk: bytes, final: bool) -> bytes:
        """Emit complete envelopes immediately, retaining only an incomplete frame."""
        if len(chunk) > 4 * _MAX_FRAME:
            raise ValueError("Oversized Claude chunk")
        if self.ended and chunk:
            raise ValueError("Data after Connect end")
        self.buffer.extend(chunk)
        output = bytearray()
        offset = 0
        while len(self.buffer) - offset >= _HEADER.size:
            flags, size = _HEADER.unpack_from(self.buffer, offset)
            if flags > 3 or (flags & 1 and not self.gzip_allowed) or size > _MAX_FRAME:
                raise ValueError("Unsupported Claude Connect frame")
            end = offset + _HEADER.size + size
            if end > len(self.buffer):
                break
            body = bytes(self.buffer[offset + _HEADER.size:end])
            offset = end
            plain = _bounded_gzip(body, _MAX_FRAME) if flags & 1 else body
            if flags & 2:
                if offset != len(self.buffer) or any(row[2].pending for row in self.blocks.values()):
                    raise ValueError("Unexpected Claude stream end")
                self.ended = True
            else:
                response = TimelineResponse.FromString(plain)
                if self._event(response.event):
                    if response.ByteSize() > _MAX_FRAME:
                        raise ValueError("Oversized Claude response")
                    body = response.SerializeToString()
                    if flags & 1:
                        body = gzip.compress(body, mtime=0)
            if len(body) > _MAX_FRAME or len(output) + _HEADER.size + len(body) > 4 * _MAX_FRAME:
                raise ValueError("Oversized Claude chunk")
            output.extend(_HEADER.pack(flags, len(body)))
            output.extend(body)
        del self.buffer[:offset]
        if final and not self.ended:
            raise ValueError("Incomplete Claude stream")
        return bytes(output)


class TimelineEvents:
    """Claude wraps the same Connect stream in single-line Base64 data events."""

    def __init__(self, timeline: Timeline):
        self.timeline = timeline
        self.buffer = bytearray()
        self.pending = b""

    def feed(self, chunk: bytes, final: bool) -> bytes:
        if len(chunk) > 4 * _MAX_FRAME:
            raise ValueError("Oversized Claude chunk")
        start = 0
        search = max(0, len(self.buffer) - 1)
        self.buffer.extend(chunk)
        output = bytearray()
        while (end := self.buffer.find(b"\n\n", search)) >= 0:
            event = self.buffer[start:end]
            search = start = end + 2
            if len(event) > _MAX_EVENT_DATA + 6 or b"\n" in event or b"\r" in event or self.timeline.ended:
                raise ValueError("Invalid Claude event")
            if event.startswith(b":"):
                continue
            if not event.startswith(b"data: ") or len(event) == 6:
                raise ValueError("Unsupported Claude event")
            # Event cuts may split a Base64 quartet or a Connect frame.
            data = self.pending + event[6:]
            size = len(data) - len(data) % 4
            self.pending = data[size:]
            output.extend(base64.b64decode(data[:size], validate=True))
        del self.buffer[:start]
        if len(self.buffer) > _MAX_EVENT_DATA + 7:
            raise ValueError("Oversized Claude event")
        if final and (self.buffer or self.pending):
            raise ValueError("Incomplete Claude event")
        return self.timeline.feed(bytes(output), final)
