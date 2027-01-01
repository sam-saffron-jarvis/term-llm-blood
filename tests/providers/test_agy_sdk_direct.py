"""Run Blood -> pinned SDK -> fake local agy ACP with real permission + MCP roundtrip."""
from pathlib import Path
import shutil
from chatgpt_driver import GPT
from guardian_fixture import ALLOW, DENY

model = 'gemini-4-neon-high'
for decision in (None, ALLOW, DENY, 'bad verdict'):
    with GPT() as g:
        peer = g.root/'agy'
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'support' / 'acp_sdk_peer.py', peer)
        peer.chmod(0o700)
        g.token = 'test-only-fake-token-123456'
        # The configured proxy is for the reviewer only; agy uses a direct login.
        g.env.update(PATH=f'{g.root}:/usr/bin:/bin', SECRET_FOR_TEST='do-not-inherit')
        if decision is None:
            g.config.write_text('default_provider: agy-bin\nproviders:\n  agy-bin: {model: ' + model + '}\n')
            r = g.run('ask', '--tools', 'none', 'TEXT', timeout=22)
        else:
            g.config.write_text(g.config.read_text().replace('fake-test-only', g.token) + '''
agents:
  preferences:
    developer:
      provider: agy-bin
      model: gemini-4-neon-high
      allowed_models: ['agy-bin:gemini-4-neon-high']
''')
            g.turns = [decision]
            r = g.run('ask','@developer','--tools','shell','--approval','auto','PROPOSE append x once to count.txt', timeout=30)
        log = g.root/'events'
        events = log.read_text().splitlines() if log.exists() else []
        assert r.returncode == 0 and b'FINISHED' in r.stdout, (events, r)
        count = g.root/'count.txt'
        if decision == ALLOW:
            assert count.read_bytes() == b'x'
        else:
            assert not count.exists()
        assert events.count(model) == events.count('prompt') == (1 if decision is None else 2), events
        if decision is None:
            assert not g.requests and not g.gets
        else:
            assert events.count('permission') == events.count('receipt') == 1, events
            review, = g.requests
            assert 'count.txt' in str(review) and not review.get('tools')
print('OK: direct ACP, exact Neon High selection, permission, tool handoff, Guardian allow/deny/malformed, replay')
