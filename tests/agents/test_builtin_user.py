"""Role identity comes from the embedded registry, never from a user-supplied name."""
from ask_driver import Ask

root = '.config/term-llm/agents/developer/'
files = {root+'agent.yaml':'name: developer\ntools: {enabled: [read_file]}\n', root+'system.md':'Fixture custom agent'}
with Ask(['@developer'], files=files) as f:
    assert f.finish() == 0, f.stderr
    req, = f.requests
    assert req['messages'][0]['content'] == 'Fixture custom agent'
    assert {t['function']['name'] for t in req['tools']} == {'read_file', 'manage_workspace'}
with Ask(['@developer'], files={**files, root+'system.md': 'Repo: {{git_repo}} {{!git_repo}}'}) as f:
    assert f.finish() == 0, f.stderr
    req, = f.requests
    assert req['messages'][0]['content'] == 'Repo:  {{git_repo}}'
    assert {t['function']['name'] for t in req['tools']} == {'read_file', 'manage_workspace'}
# auto_run grants nothing, and no built-in tools or allow list are inherited.
with Ask(['@developer'], files={**files, root+'agent.yaml': 'name: developer\nshell: {auto_run: true}'}) as f:
    assert f.finish() == 0, f.stderr
    assert not f.requests[0].get('tools'), f.requests[0]
print('OK: untrusted shadows cannot inherit built-in authority')
