"""Attribution is host-owned on both OpenCode wires, even on direct endpoints."""
import sys
from opencode_fixture import OC, resp

with OC(sys.argv[1]) as f:
    base = ('default_provider: opencode-go\nproviders:\n  opencode-go:\n'
            '    model: gpt-6-luna\n    api_key: fixture\n'
            f'    base_url: "{f.url}/v1"\n    headers:\n')
    f.turns = [resp('OK')]
    for key in ['X-OpenCode-Client', 'X-OpenCode-Session', 'session-id']:
        f.config.write_text(base + f'      {key}: example\n')
        r = f.run('ask', '--no-spinner', '--text', '-p', 'opencode-go:gpt-6-luna', 'test')
        assert r.returncode and not f.requests, key
    f.config.write_text(base + '      X-Fixture: example\n')
    r = f.run('ask', '--no-spinner', '--text', '-p', 'opencode-go:gpt-6-luna', 'test')
    assert r.returncode == 0 and f.posts[0]['headers']['x-fixture'] == 'example'
print('OK: managed OpenCode and Responses headers')
