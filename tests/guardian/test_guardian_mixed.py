"""Run the actual tb launcher in a disposable home, with both peers on loopback."""
from pathlib import Path
from guardian_fixture import Guard, Terminal, SHELL, ALLOW, DENY
from chatgpt_driver import GPT
import shutil

for decision in [ALLOW,DENY,'malformed']:
    with Guard(calls=[SHELL],model='qwen3.5:9b') as fg, GPT() as proxy:
        home=fg.root; exe=home/'.local/bin/tb';exe.parent.mkdir(parents=True)
        shutil.copy2(Path(__file__).resolve().parents[2]/'tests/testdata/tb-wrapper.sh',exe)
        (exe.parent/'term-llm-blood').symlink_to(fg.exe)
        fg.file.write_text(proxy.config.read_text().replace('  chatgpt:\n',f'''  ollama:
    type: ollama
    base_url: http://127.0.0.1:{fg.port}/v1
    model: gemma4:26b
  chatgpt:
    fast_model: gpt-6-luna-low
'''));fg.file.chmod(0o600)
        proxy.turns=[decision]
        t=Terminal(str(exe),[str(exe),'chat','@developer'],fg.env,home,26,118)
        try:
            t.expect('Type a message');t.expect('qwen3.5:9b · auto')
            t.send(b'Append x once to count.txt using shell\r');t.expect('FINISHED',6)
            t.expect_idle();t.send(b'/quit\r');t.finish()
        finally:t.close()
        assert len(fg.main)==2 and not fg.reviews
        review,=proxy.requests
        assert review['model']=='gpt-6-luna' and review['reasoning']['effort']=='low'
        assert not review.get('tools') and '>>> APPROVAL REQUEST START' in str(review)
        if decision==ALLOW:assert (home/'count.txt').read_bytes()==b'x'
        else:assert not (home/'count.txt').exists()
print('OK: tb chat @developer, Qwen foreground + delegated fast ChatGPT reviewer, allow/deny/bad response')
