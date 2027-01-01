"""Check actual image replay to Responses with matching call IDs."""
from chatgpt_driver import GPT
from test_tools_media import make_png
from test_tools_gpt import tool_turn, CALL_ID
import base64, json

with GPT() as g:
    (g.root/'chart.png').write_bytes(make_png())
    turn=tool_turn(json.dumps({'file_path':'chart.png'}))
    for event in turn:
        if 'item' in event:
            event['item']['name']='view_image'
    g.turns=[turn,'Viewed chart']
    r=g.run('ask','--tools','view_image','Inspect chart')
    # Go's non-porcelain ask prints a tool status row before the final text.
    assert r.returncode==0 and r.stdout.strip().endswith(b'Viewed chart'),r
    assert b'view_image' in r.stdout,r
    call,result,user=g.requests[-1]['input'][-3:]
    assert call['call_id']==result['call_id']==CALL_ID and call['name']=='view_image'
    [part]=user['content']
    assert user['role']=='user' and part['type']=='input_image'
    mime,encoded=part['image_url'].split(',',1)
    assert mime=='data:image/png;base64' and base64.b64decode(encoded)==make_png()
print('OK: ChatGPT received the tool result and full, matching PNG bytes')
