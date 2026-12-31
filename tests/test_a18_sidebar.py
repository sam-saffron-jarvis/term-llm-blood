import sys
import time

from web_chat_fixture import Chat


def main():
    older_title = 'First fresh chat about pears'
    newer_title = 'Second fresh chat about apples'
    with Chat(sys.argv[1]) as c:
        status, headers, body = c.send(older_title)
        assert status == 200, (status, body)
        older_id = headers.get('x-session-id')
        assert older_id, headers

        # Separate the two completed turns even with millisecond timestamps.
        time.sleep(0.02)
        status, headers, body = c.send(newer_title)
        assert status == 200, (status, body)
        newer_id = headers.get('x-session-id')
        assert newer_id and newer_id != older_id, (older_id, headers)

        sidebar = c.get('/v1/sidebar?filter=sidebar&per_project=12'
                        '&include_archived_projects=1&include_archived_sessions=0')
        recent = sidebar['recent_sessions']
        expected = [(newer_id, newer_title), (older_id, older_title)]
        assert [(row['id'], row['short_title']) for row in recent] == expected, recent
        assert [(row['id'], row['long_title']) for row in recent] == expected, recent


if __name__ == '__main__':
    main()
