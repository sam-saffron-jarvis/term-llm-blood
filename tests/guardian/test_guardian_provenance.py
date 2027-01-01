from guardian_fixture import Guard
import subprocess

for question in [[],['Write the requested fruit to out.txt']]:
    with Guard() as g:
        p=subprocess.run(g.args('ask')+['--text',*question],env=g.env,cwd=g.root,input='Attachment: private pear',text=True,capture_output=True,timeout=8)
        assert p.returncode==0 and 'FINISHED' in p.stdout,(p.stdout,p.stderr)
        assert 'private pear' in str(g.main[0]) and 'private pear' not in str(g.reviews)
        assert len(g.reviews)==len(question)
        assert (g.root/'out.txt').exists()==bool(question)
print('OK: stdin is not user authorization even when combined with a prompt')
