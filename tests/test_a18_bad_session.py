import sys

from web_chat_fixture import Chat


def main():
    with Chat(sys.argv[1]) as c:
        status, _, body = c.send(
            'unknown session', sid='00000000-0000-4000-8000-000000000001'
        )
        assert 400 <= status < 500, (status, body)
        assert not c.posts, c.posts

        status, headers, body = c.send('first turn')
        assert status == 200, (status, body)
        sid = headers['x-session-id']
        previous = headers['x-response-id']
        assert sid and previous
        assert len(c.posts) == 1, c.posts

        status, _, body = c.send('follow-up', sid=sid, previous=previous + '-wrong')
        assert 400 <= status < 500, (status, body)
        assert len(c.posts) == 1, c.posts

        status, headers, body = c.send('follow-up', sid=sid, previous=previous)
        assert status == 200, (status, body)
        assert headers['x-session-id'] == sid, headers
        assert b'event: response.completed' in body.splitlines(), body
        assert len(c.posts) == 2, c.posts


if __name__ == '__main__':
    main()
