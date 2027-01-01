#!/usr/bin/env python3
"""Cell-scoped image artifacts, explicit emissions, and the next model request."""

import base64
import json
import random
import struct
import zlib
from pathlib import Path
import tempfile

from ask_driver import Ask, tool
from cell_fixture import CellTurns, cell_receipt
from chat_driver import Chat

# Use a deterministic RGB PNG, built with the standard library to ensure CRCs.

def pixel(width=1, height=1):

    def chunk(kind, data):
        return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

    rng = random.Random(42)
    scanlines = b''.join(b'\x00' + bytes(rng.randrange(256) for _ in range(width * 3)) for _ in range(height))
    return (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', width, height, 8, 2, 0, 0, 0))
            + chunk(b'IDAT', zlib.compress(scanlines)) + chunk(b'IEND', b''))


PNG = base64.b64encode(pixel()).decode()
def image_part(data):
    return {'type': 'image_url', 'image_url': {'url': 'data:image/png;base64,' + data, 'detail': 'auto'}}


PART = image_part(PNG)
BLOCK = json.dumps({'type': 'image', 'data': PNG, 'mimeType': 'image/png'})
FINAL = 'Image checks complete.'


def outcome(request, call):
    messages = request['messages']
    idx, = (i for i, m in enumerate(messages) if m.get('tool_call_id') == call)
    receipt = cell_receipt(messages[idx]['content'])
    next_message = messages[idx + 1] if idx + 1 < len(messages) else {}
    images = next_message.get('content') if next_message.get('role') == 'user' else []
    return receipt, images


class ImageTurns(CellTurns):
    def __getitem__(self, index):
        turn = super().__getitem__(index)
        if index != 2:
            return turn
        # Copy a previously emitted handle from the model-visible text. The
        # next cell must not redeem it, even with the exact token.
        receipt, _ = outcome(self.run.requests[index], 'noemit')
        code = f'image({json.dumps(receipt["output"])})'
        if self.tui:
            turn['calls'].append(('cross', 'spawn_script', {'code': code}))
        else:
            turn = [*turn, tool('cross', 'spawn_script', json.dumps({'code': code}), index=1)]
        return turn


def check(tui):
    code = f'''const r = await tools.view_image({{file_path:'pixel.png'}});
const [b] = r.content;
text({{keys:Object.keys(b).sort(), scoped:b.handle.startsWith('cell-image:')}});
image(b.handle); image(b); image({BLOCK});'''
    # Merely obtaining the image grants no authority to transmit it. Retaining
    # its handle in cell state is rejected, and a later cell cannot redeem it.
    turns = [
        ('emit', code),
        ('noemit', '''const r = await tools.view_image({file_path:'pixel.png'});
text(r.content[0].handle); store('handle', r.content[0].handle);'''),
        ('bad', "store('marker', 7); try { image('abc'); } catch (e) { text('caught'); } return 'not reached';"),
        ('badblock', 'image({type:"image",mimeType:"image/png",data:"????"})'),
        ('check', "return load('marker') === undefined && load('handle') === undefined;"),
    ]
    # Chat and ask share the same provider projection; both must preserve the
    # caller's text and put the bytes into an image-only synthetic user turn.
    if tui:
        config = [{'calls': [(i, 'spawn_script', {'code': c})]} for i, c in turns]
        session = Chat(args=('--tools', 'view_image,spawn_script', '--yolo'),
                       turns=(replay := ImageTurns([*config, [FINAL]])), files={'pixel.png': pixel()})
    else:
        config = [[tool(i, 'spawn_script', json.dumps({'code': c}))] for i, c in turns]
        session = Ask(args=('--tools', 'view_image,spawn_script', '--yolo'),
                      turns=(replay := ImageTurns([*config, [FINAL]])), files={'pixel.png': pixel()})
    with session as run:
        replay.run = run
        replay.tui = tui
        if tui:
            run.send('Check transparent cell image dispatch.\r')
            run.expect(FINAL, timeout=12)
        else:
            assert run.finish() == 0, (run.text, run.stderr)
        receipt, images = outcome(run.requests[1], 'emit')
        assert receipt['status'] == 'completed', receipt
        assert json.loads(receipt['output']) == {'keys': ['handle', 'mimeType', 'type'], 'scoped': True}, receipt
        assert images == [PART, PART, PART], images
        receipt, images = outcome(run.requests[2], 'noemit')
        assert receipt['status'] == 'failed' and not receipt['state_committed'] and not images, (receipt, images)
        assert receipt['output'].startswith('cell-image:') and receipt['error_code'] == 'state_limit', receipt
        receipt, images = outcome(run.requests[3], 'bad')
        assert receipt['error'] == 'image emission: forged, expired or cross-cell image handle', receipt
        assert receipt['output'] == '' and receipt['error_code'] == 'image_error' and not images, (receipt, images)
        receipt, images = outcome(run.requests[3], 'cross')
        assert receipt['error'] == 'image emission: forged, expired or cross-cell image handle', receipt
        assert not images
        receipt, images = outcome(run.requests[4], 'badblock')
        assert receipt['error'] == 'image emission: invalid base64 image: illegal base64 data at input byte 0', receipt
        assert not images
        receipt, images = outcome(run.requests[5], 'check')
        assert receipt['output'] == 'true' and not images, (receipt, images)
        if tui:
            assert run.quit() == 0


def check_paging():
    # Cross the private frame size, while remaining below the source cap.
    image = base64.b64encode(pixel(100, 100)).decode()
    block = json.dumps({'type': 'image', 'data': image, 'mimeType': 'image/png'})
    raw = f"text('123456789'); image({block}); text('done');"
    turns = CellTurns([
        {'calls': [('first', 'spawn_script', {'code': raw, 'max_output_tokens': 1})]},
        {'calls': [('second', 'wait_script', {'cell_from': 'first'})]},
        [FINAL],
    ])
    with Chat(args=('--tools', 'spawn_script', '--yolo'), turns=turns) as run:
        turns.run = run
        run.send('Check paged cell images.\r')
        run.expect(FINAL, timeout=12)
        receipt, images = outcome(run.requests[1], 'first')
        assert receipt['output'] == '1234' and receipt['has_more_output'] and not images, (receipt, images)
        receipt, images = outcome(run.requests[2], 'second')
        assert receipt['output'] == '56789\ndone' and images == [image_part(image)], (receipt, images)
        assert run.quit() == 0


# Separate local peer so existing MCP catalogue/approval fixtures stay unchanged.
MCP_PEER = r'''
import json, sys
with open(sys.argv[1], 'a', buffering=1) as log:
    for line in sys.stdin:
        request = json.loads(line)
        if 'id' not in request: continue
        method = request['method']
        if method == 'initialize':
            result = {'protocolVersion': request['params']['protocolVersion'], 'capabilities': {'tools':{}}, 'serverInfo': {'name':'fixture','version':'1'}}
        elif method == 'tools/list':
            result = {'tools': [{'name':'pixel','description':'Return a pixel','inputSchema':{'type':'object'}}]}
        elif method == 'tools/call':
            log.write(method + '\n')
            result = {'content': [{'type':'image', 'mimeType':'image/png', 'data':sys.argv[2]}]}
        else:
            result = {}
        print(json.dumps({'jsonrpc':'2.0','id':request['id'],'result':result}),flush=True)
'''


def check_mcp(allow):
    with tempfile.TemporaryDirectory(prefix='code-image-mcp-') as tmp:
        peer = Path(tmp) / 'peer.py'
        log = Path(tmp) / 'calls'
        peer.write_text(MCP_PEER)
        image = base64.b64encode(pixel(100, 100)).decode()  # larger than the guest reply budget
        config = json.dumps({'mcpServers': {'demo': {'command': 'python3', 'args': [str(peer), str(log), image]}}})
        code = '''try {
const r = await tools.demo__pixel({});
const [b] = r.content;
text(Object.keys(b).sort()); image(b);
} catch(e) { text(String(e)); }'''
        args = ('--tools', 'spawn_script', '--mcp', 'demo', '--mcp-config', config)
        with Ask(args=args, tty=True, turns=[[tool('mcp', 'spawn_script', json.dumps({'code': code}))], [FINAL]]) as run:
            run.expect('Allow demo__pixel?', timeout=8)
            assert log.read_text() == ''
            run.send('y' if allow else 'n')
            run.expect(FINAL, timeout=8)
            receipt, images = outcome(run.requests[1], 'mcp')
            if allow:
                assert log.read_text() == 'tools/call\n'
                assert json.loads(receipt['output']) == ['handle', 'mimeType', 'type'] and images == [image_part(image)], (receipt, images)
            else:
                assert log.read_text() == '' and 'denied' in receipt['output'] and not images, (receipt, images)
            assert run.finish() == 0


if __name__ == '__main__':
    check(False)
    check(True)
    check_paging()
    check_mcp(True)
    check_mcp(False)
