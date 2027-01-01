"""Do not dispatch a partially closed Messages tool turn."""
import sys
from opencode_fixture import OC, msg, mcall

turn = mcall('read_file', {'path':'train.txt'})
refusal = msg('ignored')
refusal[-2]['delta']['stop_reason'] = 'refusal'
for events in ([turn[-1]], [e for e in turn if e['type'] != 'content_block_stop'], refusal):
    with OC(sys.argv[1]) as f:
        (f.root/'train.txt').write_text('fixture')
        f.turns = [events, msg('should not be requested')]
        r = f.run('ask','--json','--no-spinner','--tools','read_file','-p','opencode-go:qwen4-max','read')
        assert r.returncode and 'tool.started' not in r.stdout and len(f.posts) == 1, events
print('OK: incomplete Messages and refusals do not become completed tool turns')
