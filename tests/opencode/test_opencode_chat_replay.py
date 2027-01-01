"""The chat continuation must retain same-turn DeepSeek reasoning, not publish it."""
from opencode_fixture import OC, answer, call
from chat_session_fixture import Terminal
import sys

with OC(sys.argv[1]) as f:
    (f.root/'wharf.txt').write_text('wharf 103\n')
    marker='artificial-tool-continuation-token'
    f.turns=[call('read_file',{'path':'wharf.txt'},reasoning=marker),answer('Ferry ready.')]
    args=[str(f.binary),'chat','--no-session','--tools','read_file','-p','opencode-go:deepseek-v4.1-flash-max']
    tty=Terminal(f.binary,args,dict(f.env,TERM='xterm-256color',LC_ALL='C.UTF-8',NO_COLOR='1'),f.root,30,120)
    try:
        tty.expect_idle(timeout=10)
        tty.send(b'Which wharf?\r')
        tty.expect_idle(timeout=12)
        assert 'Ferry ready.' in tty.screen() and marker not in tty.screen()
        tty.send(b'/quit\r'); tty.finish(timeout=10)
    finally:tty.close()
    assert len(f.posts)==2
    assistant,result=f.posts[1]['body']['messages'][-2:]
    assert result['role']=='tool' and 'wharf 103' in result['content']
    assert assistant['reasoning_content']==marker, 'assistant tool continuation lost its reasoning field'
print('OK: PTY chat read_file follow-up and assistant reasoning field')
