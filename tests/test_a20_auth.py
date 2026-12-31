from scheduler_fixture import Scheduler,job
import sys
from web_fixture import cli
assert cli(sys.argv[1],'serve','jobs','--no-auth').returncode
with Scheduler(sys.argv[1],web=True,base='/chat') as s:
    assert s.get('/v1/health')['status']=='ok'
    good=s.token;s.token='bad';assert s.api('POST','/v2/jobs',job())[0]==401;s.token=good
    assert s.get('/v2/jobs')['data']==[]
    j=s.create(job());assert s.wait(s.trigger(j['id'])['id'])['stdout']=='HELLO'
