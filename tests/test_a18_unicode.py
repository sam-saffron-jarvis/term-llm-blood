import sys

from web_chat_fixture import Chat


def main():
    prompt = 'こんにちは 🌏 — **café** and cafe\u0301\n\n> "雪"\nLiteral `\\n`'
    answer = '### Réponse 🐈\n\n```text\nλ = "你好"\n```\nLiteral `\\n`'
    with Chat(sys.argv[1]) as c:
        c.answers = [answer]
        status, headers, body = c.send(prompt)
        assert status == 200, (status, body)
        assert b'event: response.completed' in body, body
        sid = headers['x-session-id']
        assert sid, headers

        c.w.stop()
        c.w.start()
        saved = c.get('/v1/sessions?selected_only=1&include_transcript=1'
                      f'&selected_session={sid}')
        assert saved['selected_session']['id'] == sid, saved
        messages = saved['selected_transcript']['bodies']['messages']
        actual = [(m['role'], ''.join(p['text'] for p in m['parts']))
                  for m in messages]
        assert actual == [('user', prompt), ('assistant', answer)], actual


if __name__ == '__main__':
    main()
