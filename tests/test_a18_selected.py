import sys
from urllib.parse import urlencode

from web_chat_fixture import Chat


with Chat(sys.argv[1]) as c:
    prompts = ['First question?', 'Follow-up: "why"?']
    answers = ['First answer.', 'Second answer: café.']
    clients = ['selected-client-1', 'selected-client-2']
    c.answers = answers.copy()
    sid = ''
    response_ids = []
    messages = []
    for turn, prompt in enumerate(prompts, start=1):
        status, headers, body = c.send(prompt, sid=sid, client=clients[turn - 1])
        assert status == 200, (status, body)
        assert not sid or headers['x-session-id'] == sid, headers
        sid = headers['x-session-id']
        rid = headers['x-response-id']
        assert sid and rid and rid not in response_ids, headers
        response_ids.append(rid)

        query = urlencode(dict(selected_session=sid, selected_only=1, include_transcript=1))
        selected = c.get('/v1/sessions?' + query)
        assert selected['selected_session']['id'] == sid, selected
        assert selected['sessions'] == [], selected
        transcript = selected['selected_transcript']
        index, bodies = transcript['index'], transcript['bodies']
        rev = 2 * turn
        assert index['rev'] == bodies['rev'] == rev, transcript
        rows = index['rows']
        ids = list(range(1, rev + 1))
        assert rows['ids'] == rows['seqs'] == ids, rows
        assert rows['roles'] == 'ua' * turn, rows
        assert rows['response_ids'] == [r for rid in response_ids for r in ('', rid)], rows
        assert rows['client_message_ids'] == {str(2 * i): clients[i] for i in range(turn)}, rows

        current = bodies['messages']
        assert current[:len(messages)] == messages, current
        assert [m['id'] for m in current] == [m['sequence'] for m in current] == ids, current
        user, assistant = current[-2:]
        assert user['role'] == 'user' and user['client_message_id'] == clients[turn - 1], user
        assert assistant['role'] == 'assistant' and assistant['response_id'] == rid, assistant
        assert user['parts'] == [{'type': 'text', 'text': prompt}], user
        assert assistant['parts'] == [{'type': 'text', 'text': answers[turn - 1]}], assistant
        messages = current

print('A18 selected transcript: two turns OK')
