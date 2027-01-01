import sys

from web_chat_fixture import Chat, payload


def test_provider_selection(binary):
    with Chat(binary) as chat:
        for provider, model in (("ollama", "unknown-model"), ("mock", "tiny")):
            request = payload("Reject this override")
            request.update(provider=provider, model=model)
            status, _, body = chat.post(request)
            assert 400 <= status < 500, (provider, model, status, body)
            assert not chat.posts, (provider, model, chat.posts)

        request = payload("Accept the configured provider and model")
        request.update(provider="ollama", model="tiny")
        status, _, body = chat.post(request)
        assert status == 200, (status, body)
        assert b"event: response.completed" in body, body
        assert len(chat.posts) == 1, chat.posts
        assert chat.posts[0]["model"] == "tiny", chat.posts[0]


if __name__ == "__main__":
    test_provider_selection(sys.argv[1])
