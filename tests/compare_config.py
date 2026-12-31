"""Use an identical stock term-llm file and local fixtures for Go and Blood."""
import subprocess
import sys
from pathlib import Path
from ask_driver import encode
from compare_exec import response
from image_driver import Image, PNG
from test_ask import mock_openai_server


class Proxy(Image):
    token = 'fake-test-only-client'  # Go requires >=16 characters


def answer(_index, request):
    body = request.json_body
    if any(t.get('function', {}).get('name') == 'suggest_commands' for t in body.get('tools', [])):
        mime, data = response(body.get('stream') is True, 3)
    else:
        mime = 'text/event-stream'
        end = {'choices': [{'index': 0, 'delta': {}, 'finish_reason': 'stop'}]}
        data = encode('Ready') + encode(end) + b'data: [DONE]\n\n'
    return 200, data, {'Content-Type': mime}


with mock_openai_server(answer) as chat, Proxy() as h:
    config = h.root / '.config/term-llm/config.yaml'
    config.parent.mkdir(parents=True)
    data = f'''default_provider: ollama
providers:
  ollama: {{type: openai_compatible, base_url: "{chat.base_url}", model: fixture}}
ask:
  provider: ollama
  model: ask-fixture
  instructions: |-
    First line
    More: # punctuation
  max_turns: 2
exec: {{provider: ollama, model: exec-fixture, suggestions: 3}}
theme: {{spinner: "#123456"}}
''' + h.config.read_text()
    config.write_text(data)
    config.chmod(0o600)
    env = dict(HOME=str(h.root), XDG_CONFIG_HOME=str(config.parent.parent), TERM_LLM_SKIP_UPDATE_CHECK='1',
               PATH='/usr/bin:/bin', TERM='dumb', HTTP_PROXY='http://127.0.0.1:1',
               HTTPS_PROXY='http://127.0.0.1:1', NO_PROXY='127.0.0.1')
    for binary in sys.argv[1:3]:
        def run(*args):
            p = subprocess.run([str(Path(binary).resolve()), *args], cwd=h.root, env=env, stdin=subprocess.DEVNULL,
                               capture_output=True, timeout=15, check=True)
            assert config.read_text() == data
            return p.stdout

        shown = run('config')
        assert b'#123456' in shown and h.token.encode() not in shown
        start = len(chat.requests)
        assert b'Ready' in run('ask', '--text', 'hello')
        assert run('exec', '--print-only', '--auto-pick', 'show files')
        requests = [r.json_body for r in chat.requests[start:]]
        assert [r['model'] for r in requests] == ['ask-fixture', 'exec-fixture']
        assert any('First line\nMore: # punctuation' in str(m.get('content')) for m in requests[0]['messages'])
        posted = len(h.posts)
        assert run('image', 'boat', '--no-clipboard', '--no-display', '-o', '-') == PNG
        assert len(h.posts) == posted + 1 and h.posts[-1]['model'] == 'gpt-image-2.5-flare'
    assert len(h.posts) == 2 and h.posts[0] == h.posts[1]
print('PASS (Go/Blood): identical YAML, per-command models, multiline prompt and image payload')
