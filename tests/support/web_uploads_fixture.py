"""Synthetic attachment oracle on the web agent fixture's real streaming loopback provider.

The selected files live outside the configured workspace. The model reply is
released only after the provider has checked the combined multimodal turn;
Chromium and the executable still use their normal HTTP/SSE paths.
"""

import base64
import re
import secrets
import struct
import zlib

from web_agent_fixture import (
    CONTINUE_PROMPT, READ_FILE, READ_ID, READ_PROMPT, SYSTEM,
    Fixture as WebAgentFixture, last_user, receipt, text_content, tool_call, tool_names,
)

ATTACH_PROMPT = 'Review these two attached samples and report the calibration marker.'
TEXT_NAME = 'café + notes.txt'
IMAGE_NAME = 'mosaïque + tiles.png'
TEXT_TYPE = 'text/plain'
IMAGE_TYPE = 'image/png'
IMAGE_WIDTH, IMAGE_HEIGHT = 11, 7
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'


def _chunk(kind, data):
    return (struct.pack('>I', len(data)) + kind + data
            + struct.pack('>I', zlib.crc32(kind + data)))


def _png(width, height, pixels):
    stride = 3 * width
    rows = b''.join(b'\0' + pixels[i:i + stride] for i in range(0, len(pixels), stride))
    return (PNG_SIGNATURE + _chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + _chunk(b'IDAT', zlib.compress(rows)) + _chunk(b'IEND', b''))


def _png_pixels(data):
    """Decode this fixture's unfiltered RGB stream without a test dependency."""
    assert data[:8] == PNG_SIGNATURE, 'not a PNG payload'
    offset = 8
    chunks = []
    while offset < len(data):
        size, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + 8 + size
        payload = data[offset + 8:end]
        crc, = struct.unpack_from('>I', data, end)
        assert zlib.crc32(kind + payload) == crc, 'PNG chunk CRC mismatch'
        chunks.append((kind, payload))
        offset = end + 4
    assert [kind for kind, _ in chunks] == [b'IHDR', b'IDAT', b'IEND'], 'fixture PNG chunks changed'
    width, height, depth, colors, method, filt, interlace = struct.unpack('>IIBBBBB', chunks[0][1])
    assert (width, height, depth, colors, method, filt, interlace) == (
        IMAGE_WIDTH, IMAGE_HEIGHT, 8, 2, 0, 0, 0), 'fixture PNG dimensions or format changed'
    stride = 1 + 3 * width
    rows = zlib.decompress(chunks[1][1])
    assert len(rows) == stride * height and not any(rows[::stride]), 'unexpected fixture PNG rows'
    return b''.join(rows[i + 1:i + stride] for i in range(0, len(rows), stride))


class Fixture(WebAgentFixture):
    """Default scenario: attach, optionally approve one web agent read, and continue.

    The inherited ``reply=`` override, ``serve()``, and request capture are
    also usable for control cases and comparisons against older executables.
    """

    text_type = TEXT_TYPE
    image_type = IMAGE_TYPE
    image_width = IMAGE_WIDTH
    image_height = IMAGE_HEIGHT

    def __init__(self, reply=None, *, approval=False, **kwargs):
        self.approval = approval
        super().__init__(reply=reply, **kwargs)

    def _setup(self, root):
        super()._setup(root)
        attachments = root / 'attachments'
        attachments.mkdir(mode=0o700)
        self.text_path = attachments / TEXT_NAME
        self.image_path = attachments / IMAGE_NAME
        self.marker = secrets.token_hex(16)
        self.text_bytes = (f'Calibration marker: {self.marker}\n'
                           '  naïve café — 雪 — 🧪\n'
                           f'Second sample: {secrets.token_hex(16)}\n').encode('utf-8')
        self.image_pixels = secrets.token_bytes(3 * IMAGE_WIDTH * IMAGE_HEIGHT)
        self.image_bytes = _png(IMAGE_WIDTH, IMAGE_HEIGHT, self.image_pixels)
        self.text_path.write_bytes(self.text_bytes)
        self.image_path.write_bytes(self.image_bytes)
        self.attach_answer = f'Attached samples verified. Calibration marker: {self.marker}.'
        self.continue_answer = f'Earlier attachment marker: {self.marker}.'
        if self.approval:
            self.attach_answer += ' ' + self.read_answer
            self.continue_answer += f' Earlier repository value: {self.read_value}.'

    def assert_attachments(self, body, latest=True):
        """Check exact doc and image in one user turn with the original prompt.

        Go combines file text and the prompt before the image and appends an
        image path hint. The candidate preserves composer order without hints.
        ``latest=False`` checks the prior turn and ensures the continuation
        is not another attachment-bearing turn.
        """
        messages = body['messages']
        assert any(m['role'] == 'system' and SYSTEM in text_content(m) for m in messages), (
            'installed profile missing on attachment request')
        users = [m for m in messages if m['role'] == 'user']
        candidates = [i for i, m in enumerate(users) if ATTACH_PROMPT in text_content(m)]
        assert len(candidates) == 1, ('expected one attached user prompt', len(candidates))
        index, = candidates
        assert (index == len(users) - 1) == latest, 'attachment turn out of order'
        parts = users[index]['content']
        assert isinstance(parts, list), 'attachment user content is not multimodal'
        image_indexes = [i for i, p in enumerate(parts) if p.get('type') == 'image_url']
        assert image_indexes == [1], 'expected exactly one image after the document'
        texts = [p for p in parts if p.get('type') == 'text']
        assert len(texts) == 2 and len(parts) == 3, 'unexpected attachment content parts'
        start = f'--- BEGIN USER-PROVIDED FILE: {TEXT_NAME} ({TEXT_TYPE}) ---'
        stop = f'--- END USER-PROVIDED FILE: {TEXT_NAME} ---'
        # Check the exact UTF-8 between fence lines, including leading spaces,
        # newlines, and a second independent nonce. Merely echoing a marker or
        # filename does not satisfy the oracle.
        pattern = rf'{re.escape(start)}\n```(?:text)?\n(.*?)\n```\n{re.escape(stop)}'
        header = parts[0]['text']
        match = re.search(pattern, header, re.S)
        assert match and match[1].encode('utf-8') == self.text_bytes, 'text attachment payload changed or missing'
        assert sum(text_content(m).count(self.marker) for m in users) == 1, 'duplicate document payload'
        if self._go:
            assert header[match.end():].strip() == ATTACH_PROMPT, 'Go did not keep the user prompt after the doc'
        else:
            assert header[match.end():].strip() == '' and parts[2]['text'] == ATTACH_PROMPT, (
                'prompt must be a separate text part after the ordered uploads')
            assert str(self.root) not in header, 'attachment unexpectedly revealed a filesystem path'
        url = parts[1]['image_url']['url']
        prefix = 'data:image/png;base64,'
        assert url.startswith(prefix), 'expected inline PNG data bytes, not a URL or a path'
        raw = base64.b64decode(url[len(prefix):], validate=True)
        assert raw == self.image_bytes, 'provider PNG bytes differ from selected file'
        assert _png_pixels(raw) == self.image_pixels, 'provider PNG pixels differ from selected file'
        for i, user in enumerate(users):
            content = user['content']
            if i != index and isinstance(content, list):
                assert all(p.get('type') == 'text' for p in content), 'unexpected image in another user turn'

    def reply(self, body, index):
        messages = body['messages']
        prompt = last_user(body)
        if ATTACH_PROMPT not in prompt and prompt != CONTINUE_PROMPT:
            if any(m['role'] == 'user' and ATTACH_PROMPT in text_content(m) for m in messages):
                self.assert_attachments(body, latest=False)
            return super().reply(body, index)

        expected = set(self._enabled)
        if self._go:
            expected |= {'manage_workspace', 'read_url', 'web_search'}
        assert tool_names(body) == expected, 'attachment changed the configured tool set'
        assert all(self.deny_value not in text_content(m) for m in messages), 'denied bytes reached provider'
        has_read = any(m.get('tool_call_id') == READ_ID for m in messages)
        if prompt == CONTINUE_PROMPT:
            self.assert_attachments(body, latest=False)
            assert any(m['role'] == 'assistant' and self.attach_answer in text_content(m) for m in messages), (
                'previous attachment answer missing on continuation')
            read_requested = any(m['role'] == 'user' and text_content(m) == READ_PROMPT for m in messages)
            if self.approval or read_requested:
                assert self.read_value in receipt(messages, READ_ID, 'read_file', {'path': READ_FILE}), (
                    'approved read receipt missing on continuation')
            return self.continue_answer

        self.assert_attachments(body)
        if self.approval:
            args = {'path': READ_FILE}
            if not has_read:
                assert all(self.read_value not in text_content(m) for m in messages), 'read bytes arrived before approval'
                return tool_call(READ_ID, 'read_file', args)
            assert self.read_value in receipt(messages, READ_ID, 'read_file', args), 'actual approved read receipt missing'
        else:
            assert not has_read, 'unexpected read receipt on attachment-only turn'
        return self.attach_answer
