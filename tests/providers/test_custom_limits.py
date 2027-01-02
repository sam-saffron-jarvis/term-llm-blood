"""Legacy ceilings and CLI companion refusals must precede provider traffic."""
import os,sys,subprocess,tempfile
from pathlib import Path
cli=Path(sys.argv[1]).resolve()
with tempfile.TemporaryDirectory() as td:
    conf=Path(td)/'test.yaml'
    def reject(args,reason):
        result=subprocess.run([cli,'--config',conf,*args],cwd=td,stdin=subprocess.DEVNULL,env={'HOME':td,'PATH':'/usr/bin'},text=True,capture_output=True,timeout=4)
        assert result.returncode!=0 and not result.stdout and reason in result.stderr,(args,result.stdout,result.stderr)
    conf.write_text('providers:\n  ollama: {allowed_models: [permitted]}\n  chatgpt: {enabled: false}\n')
    reject(['ask','-p','ollama:denied','x'],'allowed_models');reject(['ask','-p','chatgpt:gpt-fixture','x'],'disabled')
    conf.write_text('default_provider: claude-bin\n')
    reject(['ask','x'],'not installed')
    reject(['ask','-p','grok-bin','x'],'scoped proxy')
    for name in ('grok-bin','claude-bin'):
        reject(['exec','-p',name,'--print-only','x'],'exec needs tool support')
    for name in ('vibe-bin','cursor-bin'):
        reject(['ask','-p',name,'x'],'engine-managed')
    conf.write_text('proxy: {providers: [grok-bin], url: "http://127.0.0.1:1", token: fixture-not-a-real-token}\n')
    reject(['ask','-p','grok-bin','--tools','read_file','x'],'--tools none')
    reject(['models','--stale','--refresh'],'if any flags in the group [stale refresh] are set')
print('OK: disabled/allowed_models, explicit companion and no-tool gates')
from chatgpt_driver import GPT
with GPT() as g:
    g.config.write_text(g.config.read_text().replace('    type: chatgpt','    type: chatgpt\n    allowed_models: [gpt-6.2-sol]'))
    for suffix in ['-max','-medium-x','-medium-high','-other']:
        r=g.run('ask','-p','chatgpt:gpt-6.2-sol'+suffix,'x')
        assert r.returncode!=0 and b'allowed_models' in r.stderr and not g.gets
    g.turns=['approved']
    r=g.run('ask','-p','chatgpt:gpt-6.2-sol-medium','--text','x')
    assert r.returncode==0 and r.stdout==b'approved\n\n',(r.stdout,r.stderr)
    assert g.requests[0]['model']=='gpt-6.2-sol' and g.requests[0]['reasoning']['effort']=='medium'
print('OK: ChatGPT provider model ceiling follows actual wire effort parsing')
