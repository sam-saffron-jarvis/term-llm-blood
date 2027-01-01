"""Restart must not re-issue a child whose effects are unknown."""
import sys,time
from scheduler_fixture import Scheduler,job
with Scheduler(sys.argv[1]) as s:
    spec=s.create(job('in-progress','/usr/bin/sleep',['5']))
    rid=s.trigger(spec['id'])['id']
    for _ in range(50):
        if s.get('/v2/runs/'+rid)['status']=='running':break
        time.sleep(.04)
    else:raise AssertionError('not started')
    s.stop();s.start()
    run=s.get('/v2/runs/'+rid)
    assert run['status']=='failed' and run['error']=='interrupted',run
    assert len(s.get('/v2/runs')['data'])==1
