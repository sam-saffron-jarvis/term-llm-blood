"""A39: mixed text and PNG attachments on the native Blood Ollama route."""

import base64
import os
import struct
import sys
import zlib

from ask_images_fixture import SENTINEL, fixture


QUESTION = 'A39: compare the evidence — exactly as supplied.'
SYSTEM = 'A39 mixed-input system fixture.'
PIPE = 'A39 inline pipe: café\n\n'
INLINE_LIMIT = 16


def png_pixel(color_type, pixels, compression):
    def chunk(kind, data):
        return (struct.pack('>I', len(data)) + kind + data
                + struct.pack('>I', zlib.crc32(kind + data)))

    header = struct.pack('>IIBBBBB', 1, 1, 8, color_type, 0, 0, 0)
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', header)
            + chunk(b'IDAT', zlib.compress(b'\x00' + pixels, compression))
            + chunk(b'IEND', b''))


def assert_inference(case, result, text, images):
    assert result.returncode == 0, f'ask exited with status {result.returncode}'
    assert SENTINEL.encode('ascii') in result.stdout, 'fixture inference reply missing'
    inference_attempts = [path for method, path in case.attempts
                          if method == 'POST' and path in ('/api/chat', '/v1/chat/completions')]
    assert inference_attempts == ['/v1/chat/completions'], 'wrong inference route or retry'
    assert len(case.requests) == 1, 'expected one well-formed inference request'
    _, body = case.requests[0]
    assert body.get('model') == 'fixture', 'wrong fixture model'
    messages = body['messages']
    assert [message['role'] for message in messages] == ['system', 'user'], (
        'expected the initial user turn immediately after system, with no extra turns'
    )
    assert messages[0]['content'] == SYSTEM, 'system text changed'
    user = messages[1]
    assert set(user) == {'role', 'content'}, 'unexpected user metadata or native Ollama key'
    parts = user['content']
    assert isinstance(parts, list), 'user content was not structured'
    if text is not None:
        assert parts[:1] == [{'type': 'text', 'text': text}], (
            'text framing, order, or question changed (including any PNG path or base64 leak)'
        )
        parts = parts[1:]
    assert len(parts) == len(images), 'an image was dropped, duplicated, or replaced by text'
    prefix = 'data:image/png;base64,'
    for part, expected in zip(parts, images):
        assert set(part) == {'type', 'image_url'} and part['type'] == 'image_url', (
            'expected a structured image part without attachment metadata'
        )
        url_object = part['image_url']
        assert set(url_object) == {'url'}, 'unexpected image URL metadata'
        url = url_object['url']
        assert url.startswith(prefix), 'image part lacks the PNG data URL prefix'
        assert base64.b64decode(url[len(prefix):], validate=True) == expected, (
            'PNG bytes changed or arrived out of order'
        )


def mixed_inputs(binary, first, second, pipe_image):
    for stdin, extra, stdin_frame, images in (
        (PIPE.encode('utf-8'), (), '<<<<< STDIN >>>>>\n' + PIPE + '<<<<< END STDIN >>>>>\n',
         (first, second)),
        (pipe_image, ('--inline-max-bytes', str(INLINE_LIMIT)), '', (first, second, pipe_image)),
    ):
        with fixture(binary) as case:
            # Use absolute file operands so framing can assert the exact original
            # labels, without relying on the fixture subprocess's cwd name.
            first_path = case.root / 'first-screen.png'
            picked_path = case.root / 'picked.txt'
            second_path = case.root / 'second-screen.bin'
            note_path = case.root / 'note.png'
            first_path.write_bytes(first)
            picked_path.write_text('omit first\nselected α row\nomit last\n', encoding='utf-8')
            second_path.write_bytes(second)
            note_path.write_text('This file is text, despite its suffix.', encoding='utf-8')
            expected = (
                f'<<<<< FILE: {picked_path}:2-2 >>>>>\n'
                'selected α row\n'
                '<<<<< END FILE >>>>>\n'
                f'<<<<< FILE: {note_path} >>>>>\n'
                'This file is text, despite its suffix.\n'
                '<<<<< END FILE >>>>>\n'
                f'{stdin_frame}\n{QUESTION}'
            )
            result = case.ask('-p', 'ollama:fixture', '-m', SYSTEM,
                              '-f', str(first_path), '--file', f'{picked_path}:2-2',
                              '-f', str(second_path), '-f', str(note_path),
                              *extra, stdin=stdin, prompt=QUESTION)
            assert_inference(case, result, expected, images)


def main(binary):
    # RGB with an uncompressed deflate block, RGBA with compressed deflate,
    # and a separate grayscale pipe. All three original encodings must survive.
    first = png_pixel(2, b'\xff\x00\x12', 0)
    second = png_pixel(6, b'\x01\xcd\x00\x81', 9)
    pipe_image = png_pixel(0, b'\xa3', 6)
    assert len(pipe_image) > INLINE_LIMIT, 'fixture PNG must exceed the explicit inline threshold'
    mixed_inputs(binary, first, second, pipe_image)
    with fixture(binary) as case:
        result = case.ask('-m', SYSTEM, '--inline-max-bytes', str(INLINE_LIMIT),
                          stdin=pipe_image, prompt=None)
        assert_inference(case, result, None, (pipe_image,))


if __name__ == '__main__':
    if len(sys.argv) != 2 or not os.path.isabs(sys.argv[1]):
        raise SystemExit('usage: test_images_mixed.py /absolute/path/to/term-llm')
    main(sys.argv[1])
