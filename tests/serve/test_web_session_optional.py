import json
import sys

from web_chat_fixture import Chat


def main():
    with Chat(sys.argv[1]) as c:
        status, _, body = c.post({'input': 'plain text', 'stream': True})
        assert status == 200, (status, body)
        data = [line[6:] for line in body.splitlines() if line.startswith(b'data: ')]
        assert data and data[-1] == b'[DONE]', body
        assert len(data) > 1 and json.loads(data[-2])['type'] == 'response.completed', body

        assert len(c.posts) == 1, c.posts
        request = c.posts[0]
        assert request['model'] == 'tiny' and request['stream'] is True, request
        assert [(m['role'], m['content']) for m in request['messages']] == [
            ('system', 'You are a helpful assistant.'),
            ('user', 'plain text'),
        ], request


if __name__ == '__main__':
    main()
