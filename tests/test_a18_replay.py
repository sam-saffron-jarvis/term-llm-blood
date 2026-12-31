import sys

from web_chat_fixture import Chat


def main():
    with Chat(sys.argv[1]) as c:
        prompt = 'A new chat replay test'
        client = 'a18-new-chat-replay'

        status, _, body = c.send(prompt, sid='', client=client)
        assert status == 200, (status, body)
        assert b'event: response.completed' in body, body
        assert len(c.posts) == 1, c.posts

        status, _, body = c.send(prompt, sid='', client=client)
        assert status == 409, (status, body)
        assert len(c.posts) == 1, f'replay dispatched to provider: {c.posts!r}'


if __name__ == '__main__':
    main()
