import json
import sys

from web_fixture import Web


def read_inventory(web, path):
    status, _, body = web.get('/chat' + path)
    assert status == 200, (path, status, body)
    payload = json.loads(body)
    assert isinstance(payload, dict), (path, payload)
    return payload


def main(binary):
    with Web(binary, '--base-path', '/chat') as web:
        agents = read_inventory(web, '/v1/agents')
        names = [entry['name'] for entry in agents['agents']]
        assert 'developer' in names and len(names) >= 1, agents
        assert agents['selectable'] == names, agents
        actions = agents['approval_actions']
        assert isinstance(actions, dict), agents
        assert actions.get('') is False and actions.get('developer') is True, agents

        skills = read_inventory(web, '/v1/skills')
        for key in ('skills', 'diagnostics', 'runs'):
            assert skills[key] == [], skills

        widgets = read_inventory(web, '/admin/widgets/status')
        assert widgets['widgets'] == [], widgets

        extensions = read_inventory(web, '/admin/extensions/status')
        assert isinstance(extensions['activation_generation'], str), extensions
        assert extensions.get('extensions') in (None, []), extensions


if __name__ == '__main__':
    main(sys.argv[1])
