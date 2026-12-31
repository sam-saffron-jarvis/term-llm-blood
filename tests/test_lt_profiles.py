"""Switch to a disposable profile, then run only its approved fixture script."""
from chat_driver import Chat


def call(name,args):
    return {'calls': [('id_'+name,name,args)]}


def approve(s,name):
    s.expect('Allow '+name+'?')
    s.expect('y/n')
    s.send('y')


def finish(s):
    s.expect('All done',timeout=10)
    s.expect_idle()
    assert s.quit()==0


def profiles():
    turns=[call('initiate_handover',{'agent':'lab'}),call('run_agent_script',{'script':'word','args':'tulip'}),['All done']]
    with Chat(args=('--tools','initiate_handover,run_agent_script'),turns=turns) as s:
        profile=s.root/'.config/term-llm/agents/lab'
        (profile/'scripts').mkdir(parents=True)
        (profile/'system.md').write_text('Test profile number 23.')
        script=profile/'scripts/word'
        script.write_text('#!/bin/sh\nprintf "Profile result: %s\\n" "$1"\n')
        script.chmod(0o700)
        s.send('Switch, then print the word\r')
        approve(s,'initiate_handover')
        approve(s,'run_agent_script')
        finish(s)
        second=s.requests[1]['messages']
        assert second[0]=={'role':'system','content':'Test profile number 23.'},second
        result=s.requests[2]['messages'][-1]['content']
        assert 'Profile result: tulip' in result,result


if __name__=='__main__':
    profiles()
    print('OK: handover changes subsequent system instruction and runs one profile script')
