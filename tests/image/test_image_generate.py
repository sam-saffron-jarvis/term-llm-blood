#!/usr/bin/env python3
"""Test delegated image generation: python3 -B tests/image/test_image_generate.py BINARY."""

import json

from image_driver import PNG, Image


DISCOVERY_PATH = "/_proxy/client/v2/providers"
ROUTE = "/fixture/chatgpt/"
DEFAULT_MODEL = "gpt-image-2.5-flare"
CONFIGURED_MODEL = "gpt-image-2.5-sunburst"
PINNED_MODEL = "gpt-image-2.6-flare"
PROMPT = 'Paint a "blue" square on paper — café.'


def set_configured_model(h, model):
    # Keep the fixture-owned loopback proxy config, varying only image settings.
    proxy_config = h.config.read_text().split("\nimage:", 1)[0].rstrip()
    image_config = "" if model is None else f"image:\n  chatgpt:\n    model: {model}\n"
    h.config.write_text(f"{proxy_config}\n{image_config}")


def assert_generation(h, result, model, *, route=ROUTE, size="auto", quality="auto",
                      background="auto"):
    assert result.returncode == 0, result.stderr
    assert h.gets == [DISCOVERY_PATH], h.gets
    assert h.paths == [route + "images/generations"], h.paths
    assert h.posts == [{
        "model": model,
        "prompt": PROMPT,
        "size": size,
        "quality": quality,
        "background": background,
    }], h.posts
    (headers,) = h.headers
    assert headers.get("authorization") == "Bearer fake-test-only", "wrong proxy authorization"
    assert "x-api-key" not in headers and "cookie" not in headers, "unexpected second auth method"
    for name, value in {
        "accept": "application/json",
        "content-type": "application/json",
        "originator": "term-llm",
    }.items():
        assert headers.get(name) == value, (name, headers.get(name))
    assert b"fake-test-only" not in result.stdout + result.stderr, "proxy token leaked"


def main():
    with Image() as h:
        set_configured_model(h, None)
        result = h.run(PROMPT, "-o", "-", "--no-clipboard")
        assert_generation(h, result, DEFAULT_MODEL)
        assert result.stdout == PNG, "raw stdout must contain only the PNG"

    with Image() as h:
        set_configured_model(h, CONFIGURED_MODEL)
        result = h.run(PROMPT, "-o", "-", "--no-clipboard")
        assert_generation(h, result, CONFIGURED_MODEL)
        assert result.stdout == PNG, "raw stdout must contain only the PNG"

    with Image() as h:
        set_configured_model(h, CONFIGURED_MODEL)
        # Verify the POST uses the discovered root, not just the fixture's usual path.
        route = ROUTE + "alternate/"
        discovery = json.loads(h.discovery)
        discovery["providers"][0]["routes"][0]["local_prefix"] = route
        h.discovery = json.dumps(discovery).encode("utf-8")
        output = "custom image.png"
        result = h.run(
            "-p", "chatgpt:" + PINNED_MODEL, "--size", "2K", PROMPT,
            "--aspect-ratio", "16:9", "--quality", "low", "--background", "transparent",
            "-o", output, "--no-clipboard",
        )
        assert_generation(h, result, PINNED_MODEL, route=route, size="2560x1440",
                          quality="low", background="transparent")
        assert (h.root / output).read_bytes() == PNG, "custom path must contain the PNG"
        assert result.stdout == b"", "saved PNG must not be written to stdout"
        assert any(line.startswith(b"Saved to:") and line.endswith(output.encode())
                   for line in result.stderr.splitlines()), result.stderr

    print("OK: delegated image generation, model precedence, and custom file output")


if __name__ == "__main__":
    main()
