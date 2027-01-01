"""Check child processes against a real local provider, independent of request order."""
import json
from chat_driver import Chat
from test_tools_profiles import call, approve, finish


class Turns:
    def __init__(self, turns):
        self.turns=iter(turns)
        self.children=0

    def __len__(self):
        return 12

    def __getitem__(self,i):
        request=self.session.requests[i]
        if request.get('tools'):
            return next(self.turns)
        self.children+=1
        return ['fresh-answer-'+str(self.children)]


def run(names,turns,approvals):
    replies=Turns(turns+[['All done']])
    with Chat(args=('--tools',names),turns=replies,start=.05,gap=.01) as s:
        replies.session=s
        s.send('Small task\r')
        for name in approvals:
            approve(s,name)
        finish(s)
        results=[m['content'] for m in s.requests[-1]['messages'] if m['role']=='tool']
        assert len(results)==len(turns),results
        return [json.loads(r) for r in results],replies.children


if __name__=='__main__':
    params={'agent_name':'developer','prompt':'Reply in one word'}
    rows,children=run('queue_agent,wait_for_jobs',[
        call('queue_agent',params),call('wait_for_jobs',{'run_ids':['run-1']})],['queue_agent'])
    assert rows[0]['job_id']=='job-1' and rows[0]['run_id']=='run-1',rows
    assert children==1 and rows[1][0]['output'].strip()=='fresh-answer-1',rows
    rows,children=run('spawn_agent',[
        call('spawn_agent',{**params,'wait':0}),call('wait_agent',{'agent_ids':['agent-1']}),
        call('continue_agent',{'agent_id':'agent-1','instructions':'Again','wait':10}),
        call('list_agents',{})],['spawn_agent','continue_agent'])
    assert children==2 and rows[1][0]['output'].strip()=='fresh-answer-1',rows
    assert rows[2]['output'].strip()=='fresh-answer-2' and rows[3][0]['status']=='completed',rows
    print('OK: queued job, wait, spawn, collect, resume and list with same-provider children')
    # Cancel immediately, in the same batch. No additional model turn is
    # required before the stop, even if the child has not connected yet.
    batch={'calls':[('start','spawn_agent',{**params,'wait':0}),('stop','cancel_agent',{'agent_id':'agent-1'})]}
    replies=Turns([batch,['All done']])
    with Chat(args=('--tools','spawn_agent'),turns=replies) as s:
        replies.session=s
        s.send('Start then cancel\r')
        approve(s,'spawn_agent')
        finish(s)
        messages=next(r['messages'] for r in s.requests if r.get('tools') and r['messages'][-1]['role']=='tool')
        receipt=json.loads(messages[-1]['content'])
        assert receipt['status']=='cancelled',receipt
    print('OK: cancel_agent stopped a local child')
