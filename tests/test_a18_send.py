import json
import sys

from web_chat_fixture import Chat


def main():
    prompt = 'Say hello.'
    with Chat(sys.argv[1]) as chat:
        status, headers, body = chat.send(prompt)
        assert status == 200, (status, body)
        assert headers.get('content-type', '').split(';', 1)[0].strip().lower() == 'text/event-stream', headers
        assert headers.get('x-session-id'), headers
        assert int(headers.get('x-session-number', '0')) > 0, headers
        response_id = headers.get('x-response-id')
        assert response_id, headers

        frames = body.decode('utf-8').replace('\r\n', '\n').split('\n\n')
        assert frames[-2:] == ['data: [DONE]', ''], body
        events = []
        for frame in frames[:-2]:
            lines = frame.splitlines()
            ids = [line[4:] for line in lines if line.startswith('id: ')]
            kinds = [line[7:] for line in lines if line.startswith('event: ')]
            data = [line[6:] for line in lines if line.startswith('data: ')]
            assert len(ids) == len(kinds) == len(data) == 1 and ids[0], frame
            event = json.loads(data[0])
            assert event['type'] == kinds[0], frame
            events.append(event)

        for i, event in enumerate(events,1):
            assert event["sequence_number"]==i and event["run_epoch"]==1
            assert (event.get("response_id") or event.get("response",{}).get("id"))==response_id
        kinds = [event['type'] for event in events]
        assert kinds and kinds[0] == 'response.created' and kinds[-1] == 'response.completed', kinds
        assert kinds.count('response.created') == kinds.count('response.completed') == 1, kinds
        assert 'response.failed' not in kinds, kinds
        assert events[0]['response']['id'] == events[-1]['response']['id'] == response_id, events
        deltas = [event['delta'] for event in events if event['type'] == 'response.output_text.delta']
        assert ''.join(deltas) == 'hello world', events

        assert len(chat.posts) == 1, chat.posts
        request = chat.posts[0]
        assert request['stream'] is True and request['model'] == 'tiny', request
        user_message = request['messages'][-1]
        assert user_message['role'] == 'user' and user_message['content'] == prompt, request


if __name__ == '__main__':
    main()
