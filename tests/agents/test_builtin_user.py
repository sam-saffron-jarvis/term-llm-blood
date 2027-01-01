"""Role identity comes from the embedded registry, never from a user-supplied name."""
from ask_driver import Ask

root = '.config/term-llm/agents/developer/'
files = {root+'agent.yaml':'name: developer\ntools: {enabled: [read_file]}\n', root+'system.md':'Fixture custom agent'}
with Ask(['@developer', '--tools', 'all'], files=files) as f:
    assert f.finish() == 0, f.stderr
    req, = f.requests
    assert req['messages'][0]['content'] == 'Fixture custom agent'
    assert [t['function']['name'] for t in req['tools']] == ['read_file']
for key, body in [('system.md', '{{git_repo}}'), ('agent.yaml', 'name: developer\nshell: {auto_run: true}')]:
    with Ask(['@developer'],files={**files,root+key:body}) as f:
        assert f.finish() == 1 and not f.requests, f.stderr
print('OK: untrusted shadows cannot inherit built-in authority')
