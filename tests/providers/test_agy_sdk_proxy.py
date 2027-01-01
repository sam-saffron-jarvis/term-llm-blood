"""Authenticated discovery and failing bootstrap must never run a direct agy session."""
from pathlib import Path
from chatgpt_driver import GPT, DISCOVERY_PATH
import json
import shutil

mount = '/scoped/agy-bin/'
bootstrap = mount + '.well-known/term-llm/agy-proxy'
for selection, binds in [('  providers: [agy-bin]', True), ('', True),
                         ('  direct: [agy-bin]', False), ('  providers: []', False),
                         ('  providers: [chatgpt]', False)]:
    with GPT() as g:
        paths = []
        g.token = 'sk-tlp-synthetic-never-live-test-123456'
        g.discovery['providers'].append(dict(id='agy-bin', family='inference', routes=[
            dict(name='agy-bin', profile='agy-bin', local_prefix=mount)]))
        def get(h):
            paths.append(h.path)
            if h.valid(h.path):
                if h.path == DISCOVERY_PATH:
                    h.reply(200, [json.dumps(g.discovery).encode()])
                else:
                    h.reply(403, [b'{"error":"test-only"}'])
        g.server.RequestHandlerClass.do_GET = get
        peer = g.root/'agy'
        shutil.copyfile(Path(__file__).resolve().parents[1] / 'support' / 'acp_sdk_peer.py', peer)
        peer.chmod(0o700)
        g.env.update(PATH=f'{g.root}:/usr/bin:/bin')
        g.config.write_text(f'''default_provider: agy-bin
providers:
  agy-bin: {{model: gemini-4-neon-high}}
proxy:
  url: http://127.0.0.1:{g.server.server_port}
  token: {g.token}
{selection}
''')
        r = g.run('ask', '-p', 'agy-bin:gemini-4-neon-high', '--no-search', '--tools', 'none', 'hello', timeout=18)
        assert g.token.encode() not in r.stdout + r.stderr
        if binds:
            assert r.returncode != 0 and not (g.root/'events').exists(), (selection, r.returncode)
            assert paths == [DISCOVERY_PATH, bootstrap], (selection, paths, r.stderr)
        else:
            assert r.returncode == 0 and b'FINISHED' in r.stdout, (selection, paths, r.stderr)
            assert bootstrap not in paths and (g.root/'events').is_file()
print('OK: global proxy, explicit provider, direct exclusion, empty list and unselected route; no fallback')
