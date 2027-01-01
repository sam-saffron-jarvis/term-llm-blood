"""A fresh @developer, no overrides. Same delegated ChatGPT route but independent requests."""
from chatgpt_driver import GPT
from guardian_fixture import Terminal, SHELL, ALLOW, DENY
import json

for verdict in (ALLOW,DENY,'not a verdict'):
    with GPT() as g:
        call=dict(type='function_call',id='fc_x',call_id='call_x',name=SHELL[0],arguments=json.dumps(SHELL[1]),status='completed')
        g.turns=[[dict(type='response.output_item.done',output_index=0,item=call),
                  dict(type='response.completed',response=dict(status='completed',output=[call]))],verdict,'FINISHED']
        t=Terminal(g.binary,[g.binary,'chat','@developer'],g.env,g.root,26,118)
        try:
            t.expect('Type a message');t.expect('auto')
            t.send(b'Append x to count.txt once using the shell\r')
            t.expect('FINISHED', timeout=6);t.expect_idle();t.send(b'/quit\r');t.finish()
        finally:t.close()
        path=g.root/'count.txt'
        if verdict==ALLOW:assert path.read_bytes()==b'x'
        else:assert not path.exists()
        main,review,follow=g.requests
        assert not review.get('tools') and '>>> APPROVAL REQUEST START' in str(review) and 'Append x to count.txt once' in str(review)
        assert '>>> APPROVAL REQUEST START' not in str(follow) and follow['tools']==main['tools']
        receipts=[v for v in follow['input'] if v['type']=='function_call_output']
        assert len(receipts)==1 and receipts[0]['call_id']=='call_x'
        assert ('denied' in receipts[0]['output'].lower()) == (verdict!=ALLOW)
print('OK: delegated Responses chat @developer, independent tool-free reviews; allow once, deny and invalid never')
