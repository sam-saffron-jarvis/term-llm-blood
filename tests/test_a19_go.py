"""Cross-binary job lifecycle. Isolated loopback Go scheduler, no real jobs."""
from jobs_fixture import Jobs
import json,os,sys,subprocess,socket,time,shutil
from pathlib import Path

def journey(binary,server):
    with Jobs(binary) as f:
        with socket.socket() as s:s.bind(('127.0.0.1',0));port=s.getsockname()[1]
        cfg=f.root/'.config/term-llm/config.yaml';cfg.parent.mkdir(parents=True);cfg.write_text('default_provider: ollama\nproviders:\n  ollama:\n    type: openai_compatible\n    model: tiny\n    base_url: http://127.0.0.1:1/v1\n')
        f.env.update(TERM_LLM_JOBS_SERVER=f'http://127.0.0.1:{port}',XDG_DATA_HOME=str(f.root/'data'))
        p=subprocess.Popen([server,'serve','jobs','--port',str(port),'--token','example-token'],cwd=f.root,env=f.env,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
        def run(*args):
            result=f.run(*args,'--json');assert not result.returncode,(args,result.stderr);return json.loads(result.stdout)
        try:
            for _ in range(100):
                if p.poll()!=None:raise RuntimeError(p.stderr.read()[:320])
                try:
                    with socket.create_connection(('127.0.0.1',port),timeout=.3):break
                except OSError:time.sleep(.04)
            job=run('create','--data',json.dumps(dict(name='orchard',runner_type='program',runner_config={'command':'/usr/bin/printf','args':['PEARS']},trigger_type='manual',trigger_config={})))
            assert run('get','orchard')['id']==job['id']==run('list')[0]['id']
            assert not run('pause','orchard')['enabled'];assert run('resume','orchard')['enabled']
            assert run('update','orchard','--data','name: pear-tree')['name']=='pear-tree'
            rid=run('trigger','pear-tree')['id']
            for _ in range(80):
                detail=run('run','get',rid)
                if detail['status'] not in ('queued','claimed','running'):break
                time.sleep(.08)
            assert detail['status']=='succeeded' and detail['stdout']=='PEARS',detail
            assert run('runs','pear-tree')[0]['id']==rid
            assert run('run','events',rid)[0]['event_type']=='queued'
            assert run('delete','pear-tree')['deleted'] and not run('list')
            print('PASS: client',Path(binary).parent,'server',Path(server).parent,'actual printf -> PEARS')
        finally:p.terminate();p.wait(timeout=6)
if __name__=='__main__' and os.getenv('GO_TERM_LLM'):journey(sys.argv[1],os.environ['GO_TERM_LLM'])
