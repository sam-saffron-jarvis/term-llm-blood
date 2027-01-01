"""Reproduce the real developer-agent preference in a fresh PTY without making a turn."""
from pathlib import Path
from contextlib import closing
import sys
from chat_session_fixture import Terminal

exe = str(Path(sys.argv[1]).resolve())
model = 'gemini-4-neon-high'
config = '''default_provider: chatgpt
providers:
  chatgpt:
    model: gpt-6.2-sol-medium
    fast_model: gpt-6-luna-low
    allowed_models: [gpt-6-luna, gpt-6.2-sol]
agents:
  preferences:
    developer:
      provider: agy-bin
      model: gemini-4-neon-high
      allowed_models: ['chatgpt:*', 'agy-bin:gemini-4-neon-high']
'''
from chatgpt_driver import GPT
with GPT() as g:
    g.token = "sk-tlp-synthetic-never-live-test-123456"
    g.config.write_text(g.config.read_text().replace("fake-test-only",g.token))
    proxy = 'proxy:\n' + g.config.read_text().split('proxy:\n')[1]
    for delegated in (False, True):
        route = proxy
        if delegated:
            route = proxy.replace('[chatgpt]', '[chatgpt, agy-bin]')
        g.config.write_text(config + route)
        with closing(Terminal(exe, [exe, 'chat', '@developer'], g.env, g.root, 30, 145)) as t:
            t.expect('Type a message', timeout=6)
            t.expect(model, timeout=3)
            t.expect('auto', timeout=3)
            t.send(b'/quit\r')
            t.finish(timeout=5)
        assert not g.requests
        for key, value in [('allowed_models: [\'chatgpt:*\', \'agy-bin:gemini-4-neon-high\']',"allowed_models: ['chatgpt:*']"),
                           ('providers:\n', 'providers:\n  agy-bin: {enabled: false}\n'),
                           ('providers:\n', 'providers:\n  agy-bin: {allowed_models: [other]}\n')]:
            assert key in config
            g.config.write_text(config.replace(key, value) + route)
            r = g.run('ask', '@developer', '--tools', 'none', 'no transport')
            assert r.returncode and not r.stdout and (b'allowed_models' in r.stderr or b'disabled' in r.stderr), r
            assert not g.requests
print('OK: exact developer PTY, auto mode, both agy-bin routes; agent and provider policy preflight')
