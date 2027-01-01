"""A timed-out program releases the scheduler worker for the next run."""
import sys
from scheduler_fixture import Scheduler,job
with Scheduler(sys.argv[1]) as s:
    slow=s.create(dict(job(name='slow',command='/usr/bin/sleep',args=['4']),timeout_seconds=1))
    result=s.wait(s.trigger(slow['id'])['id'])
    assert result['status']=='timed_out',result
    quick=s.create(job(name='after-timeout',args=['AFTER_TIMEOUT']))
    result=s.wait(s.trigger(quick['id'])['id'])
    assert result['status']=='succeeded' and result['stdout']=='AFTER_TIMEOUT',result
