"""Exercise the full pinned chat selector matrix without an SDK sibling."""
import sys
from opencode_fixture import OC, answer

# Keep these cases independent of the rule generator. New family entries must
# be reviewed here rather than inferred from the program under test.
GROUPS = [
    ('low high max', 'glm-5.3 glm-5.3-fast glm-5.3-flash glm-5.4 kimi-k3.1-pro kimi-k3.1-pro-fast kimi-k3.2-flash'),
    ('high max', 'glm-5.2'), ('max', 'kimi-k3'), ('none high', 'hy4 hy4-flash hy4-preview'),
    ('none low high', 'hy3'), ('low medium high', 'step-5-preview step-5-preview-free'),
    ('low medium high xhigh max', 'beam-contributor beam-free cat-jam-free minimax-m3.1-flash minimax-m3.1-flash-free minimax-m4 space-bunny step-5'),
    ('', 'hungerg-free iceman-contributor-free longcat-2.0 longcat-2.5 longcat-2.5-free longcat-2.5-preview-free mimo-v2.5 mimo-v2.5-pro mimo-v2.6-flash mimo-v2.6-pro'),
]

with OC(sys.argv[1]) as f:
    def ask(selected):
        return f.run('ask', '--text', '--no-spinner', '-p', 'opencode-go:'+selected, 'family test')

    for bad in ('kimi-k3-low', 'minimax-m3-high', 'mimo-v2.6-flash-max', 'glm-5.3-medium'):
        assert ask(bad).returncode != 0 and not f.requests, bad
    seen = set()
    for efforts, models in GROUPS:
        for model in models.split():
            assert model not in seen
            seen.add(model)
            for effort in [None, *efforts.split()]:
                selector = model if effort is None else model+'-'+effort
                f.turns = [answer('received')]
                start = len(f.requests)
                r = ask(selector)
                assert r.returncode == 0 and r.stdout.strip() == 'received', (selector, r.stderr)
                discovery, post = f.requests[start:]
                assert discovery['path'] == '/_proxy/client/v2/providers'
                assert post['path'] == '/fixture/oc/chat/completions' and post['method'] == 'POST'
                body = post['body']
                assert body['model'] == model and body['stream'] is True, selector
                assert body.get('reasoning_effort') == effort, selector
                assert ('reasoning_effort' in body) == (effort is not None)
    print(f'OK: {len(seen)} chat IDs and {len(f.posts)} exact model/effort selectors')
