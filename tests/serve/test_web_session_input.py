import sys

from web_chat_fixture import Chat, payload


def message(content, role="user", **fields):
    return {"type": "message", "role": role, "content": content, **fields}


def main():
    image = {
        "type": "input_image",
        "image_url": "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+X2c0AAAAASUVORK5CYII=",
    }
    cases = {
        "non-user role": [message("hello", role="assistant")],
        "blank message content": [message(" \t\n")],
        "blank string input": " \t\n",
        "multiple user messages": [message("first"), message("second")],
        "attachment in content": [message([{"type": "input_text", "text": "hello"}, image])],
        "attachment alongside text": [message("hello", attachments=[image])],
    }
    with Chat(sys.argv[1]) as c:
        for n, (label, invalid_input) in enumerate(cases.items()):
            request = payload("hello", client=f"invalid-input-{n}")
            request["input"] = invalid_input
            status, _, body = c.post(request)
            assert 400 <= status < 500, (label, status, body)
            assert not c.posts, (label, c.posts)


if __name__ == "__main__":
    main()
