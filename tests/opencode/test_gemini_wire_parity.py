"""Same model, system prompt, input, credentials, and local Go v2 proxy."""
from opencode_fixture import OC, gem
import sys, subprocess, os

for model,effort in [('gemini-4-argon', 'medium'), ('gemini-4-argon-contributor','high')]:
    with OC(sys.argv[1]) as f:
        f.catalog = {'data': [{'id': model}]}
        f.metadata = {'opencode-go': {'npm': '@ai-sdk/openai-compatible', 'models': {model: {
            'id': model, 'provider': {'npm': '@ai-sdk/google'}, 'limit': {'output': 65536},
            'reasoning_options': [{'type':'effort','values':['low','medium','high']}],
        }}}}
        f.env['OPENCODE_CATALOG_BASE_URL']=f.url
        args=['ask','--no-session','--text','-m','Speak clearly.', '-p', f'opencode-go:{model}-{effort}', 'test 1']
        def capture(binary):
            f.turns=[gem('fixture-ok')]
            n=len(f.posts)
            r=subprocess.run([binary,*args],cwd=f.root,env=f.env,text=True,capture_output=True,
                             stdin=subprocess.DEVNULL,timeout=20)
            assert not r.returncode and r.stdout.strip()=='fixture-ok', (model,r.stderr)
            p,=f.posts[n:]
            h=p['headers']
            assert h['x-opencode-client']=='term-llm' and h['x-opencode-session']
            assert h['x-goog-api-key']==f.token and h['authorization']=='Bearer '+f.token
            return p['path'],p['body']
        actual=capture(f.binary)
        assert actual[0]==f'/fixture/oc/gemini/models/{model}:streamGenerateContent?alt=sse'
        if go:=os.getenv('GO_TERM_LLM'):
            expected=capture(go)
            assert actual==expected, (actual,expected)
        print('Gemini',model,effort,'Go differential' if go else 'Blood only','OK')
