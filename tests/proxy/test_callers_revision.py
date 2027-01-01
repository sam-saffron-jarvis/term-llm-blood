import sys

from proxy_fixture import Proxy


with Proxy(sys.argv[1]) as p:
    route = '/local/models'
    models = {'data': [{'id': 'tiny'}]}
    revision = p.state()['revision']
    old = p.issue(name='before')['token']
    assert p.api('GET', route, token=old) == (200, models)

    p.stop()
    config = p.cfg.read_text(encoding='utf-8')
    label = '{label: Local}'
    assert config.count(label) == 1, 'expected the fixture provider label'
    p.cfg.write_text(config.replace(label, '{label: Local Two}'), encoding='utf-8')
    p.start()

    updated = p.state()['revision']
    assert updated > revision, (revision, updated)
    before = len(p.seen)
    status, _ = p.api('GET', route, token=old)
    assert status in (401, 403), status
    assert len(p.seen) == before, 'stale grant reached the upstream'

    new = p.issue(name='after')['token']
    assert p.api('GET', route, token=new) == (200, models)
    assert len(p.seen) == before + 1, 'new grant did not reach the upstream'
