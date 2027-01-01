#!/usr/bin/env python3
"""Run against built Blood: python3 -B tests/ask/test_images_provider.py /abs/term-llm."""

import base64
from pathlib import Path
import sys

from ask_images_fixture import COMPATIBLE, MODEL, PROMPT, SENTINEL, fixture, png


OLLAMA_ONLY = b"ask PNG attachments require Ollama"
PNG_ONLY = b"unsupported ask image MIME (expected image/png)"
COMPLETIONS = "/v1/chat/completions"
DISCOVERY = "/_proxy/client/v2/providers"
# Complete GIF89a: 1x1 logical screen and image, two palette entries, one LZW
# data block (clear, black pixel, end-of-information), terminator and trailer.
GIF = bytes.fromhex("474946383961 01000100 800000 000000ffffff "
                    "2c000000000100010000 0202440100 3b")


def assert_denied(case, result, error, raw, path=None):
    assert result.returncode != 0, "expected ask to refuse this attachment"
    assert error in result.stderr, (error, result.stderr[:500])
    # All HTTP attempts, including discovery and malformed/unexpected requests.
    assert not case.attempts, f"rejected attachment reached loopback: {case.attempts}"
    assert not case.requests, "rejected attachment reached inference"
    output = result.stdout + result.stderr
    assert raw not in output and base64.b64encode(raw) not in output, "image leaked to output"
    if path is not None:
        assert str(path).encode() not in output, "attachment path leaked to output"


def assert_reply(case, result):
    assert result.returncode == 0, result.stderr[:500]
    assert result.stdout.strip() == SENTINEL.encode(), "missing fixture inference reply"
    assert case.attempts == [("POST", COMPLETIONS)], case.attempts
    assert len(case.requests) == 1, "expected exactly one inference"
    path, body = case.requests[0]
    assert path == COMPLETIONS and body["model"] == MODEL
    users = [message["content"] for message in body["messages"] if message["role"] == "user"]
    assert len(users) == 1, "expected one user message"
    return users[0]


def check_provider_selector(binary, raw):
    # An explicit incompatible selector must not fall back to a compatible default.
    named_selector = f"{COMPATIBLE}:{MODEL}"
    with fixture(binary, provider="ollama") as case:
        path = case.root / "selector-image.dat"
        path.write_bytes(raw)
        result = case.ask("-p", named_selector, "-f", str(path))
        assert_denied(case, result, OLLAMA_ONLY, raw, path)
        # The same named selector is a working inference route without images.
        content = assert_reply(case, case.ask("-p", named_selector))
        assert content == PROMPT

    # A configured incompatible default must fail before delegated discovery.
    # Ollama remains direct because only the named provider is delegated.
    with fixture(binary, provider=COMPATIBLE) as case:
        config = case.root / "config/term-llm/config.yaml"
        with config.open("a", encoding="utf-8") as stream:
            stream.write(f"\nproxy:\n  url: {case.url}\n  token: synthetic-a39-local-token\n"
                         f"  providers: [{COMPATIBLE}]\n")
        assert_denied(case, case.ask(stdin=raw), OLLAMA_ONLY, raw)

        # The compatible selector wins in the other direction; .dat is not an
        # image suffix, so this also proves recognition by bytes on the file path.
        path = case.root / "selector-image.dat"
        path.write_bytes(raw)
        content = assert_reply(case, case.ask("-p", f"ollama:{MODEL}", "-f", str(path)))
        assert isinstance(content, list) and len(content) == 2, "expected text and image parts"
        assert content[0] == {"type": "text", "text": PROMPT}, "authored prompt changed"
        image = content[1]
        assert image["type"] == "image_url", "missing structured image"
        media_type, encoded = image["image_url"]["url"].split(",", 1)
        assert media_type == "data:image/png;base64", "wrong image MIME"
        assert base64.b64decode(encoded, validate=True) == raw, "PNG bytes changed"

        # Confirm the proxy config actually enables discovery for the same
        # default route without an image. The fixture answers discovery with 404.
        start = len(case.attempts)
        result = case.ask()
        assert result.returncode != 0, "expected fixture discovery to return 404"
        assert case.attempts[start:] == [("GET", DISCOVERY)], case.attempts[start:]


def check_stateless(binary, raw):
    with fixture(binary) as case:
        db = case.root / "image-history.db"
        for extra in ((), ("--resume",)):
            result = case.ask("--session-db", db, *extra, stdin=raw, no_session=False)
            assert_denied(case, result, b"ask PNG attachments require a fresh ask without session storage", raw)
            assert not list(case.root.glob("image-history.db*")), "unexpected session database or sidecar"
        content = assert_reply(case, case.ask("--session-db", db, stdin=raw))
        assert content[0] == {"type": "text", "text": PROMPT}
        assert base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1], validate=True) == raw
        assert not list(case.root.glob("image-history.db*")), "--no-session must win"


def check_provider_rejection(binary, raw):
    with fixture(binary, reject_image=True) as case:
        result = case.ask(stdin=raw)
        assert result.returncode > 0 and not result.stdout
        assert b"Ollama request failed with PNG attachments" in result.stderr
        assert b"data:image/png" not in result.stderr and base64.b64encode(raw) not in result.stderr
        assert case.attempts == [("POST", COMPLETIONS)], "must not retry a rejected image"
        _, body = case.requests[0]
        user, = [m for m in body["messages"] if m["role"] == "user"]
        text, image = user["content"]
        assert text == {"type": "text", "text": PROMPT}
        assert base64.b64decode(image["image_url"]["url"].split(",", 1)[1], validate=True) == raw


def check_mime(binary):
    with fixture(binary) as case:
        path = case.root / "mislabeled.png"
        path.write_bytes(GIF)
        assert_denied(case, case.ask("-f", str(path)), PNG_ONLY, GIF, path)
    with fixture(binary) as case:
        assert_denied(case, case.ask(stdin=GIF), PNG_ONLY, GIF)


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f"usage: {sys.argv[0]} /absolute/path/to/term-llm")
    binary = Path(sys.argv[1])
    raw = png()
    check_provider_selector(binary, raw)
    with fixture(binary, ollama_type="openai_compatible") as case:
        assert_denied(case, case.ask(stdin=raw), OLLAMA_ONLY, raw)
    check_stateless(binary, raw)
    check_provider_rejection(binary, raw)
    check_mime(binary)
    print("OK: PNG selector/type, stateless only, no fallback or provider error echo, GIF rejection")


if __name__ == "__main__":
    main()
