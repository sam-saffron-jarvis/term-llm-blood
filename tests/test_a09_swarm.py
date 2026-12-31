"""The native worker receives the selected role, not a generic fallback."""
import json
import sys
from n06_swarm_fixture import SELECTOR, SwarmFixture

with SwarmFixture(sys.argv[1], lambda body, idx: 'fixture reply') as fx:
    roster = fx.cwd / 'agents.js'
    roles = {'developer': 'You are a developer agent', 'reviewer': 'You are an expert code reviewer'}
    agents = [{'agent': key, 'prompt': 'case-' + key} for key in roles]
    roster.write_text('export default ' + json.dumps({'agents': agents}) + ';')
    result = fx.run('swarm', '--json', '-p', SELECTOR, roster.name)
    assert result.returncode == 0, result.stderr
    rows = [json.loads(line) for line in result.stdout.splitlines()]
    assert len(fx.requests) == len(rows) == 2
    assert sorted(row['agent'] for row in rows) == sorted(roles)
    for key, role in roles.items():
        requests = [json.dumps(r) for r in fx.requests if 'case-' + key in json.dumps(r)]
        assert len(requests) == 1 and role in requests[0], key
    assert all(row['output'] == 'fixture reply' for row in rows)
print('OK: native worker roles')
