"""Exercise catalog-backed Fast and Ultrafast against the delegated Responses wire."""
import json
from pathlib import Path
import sys
import tempfile
from threading import Event

from chat_session_fixture import Terminal
from chatgpt_driver import GPT, sse_chunks
from test_custom_responses import ANSWER, PROVIDER, ResponsesServer, child_env, good_sse, write_config


with GPT() as g:
    release = Event()
    g.catalog = {'models': [{'slug': 'gpt-6.2-sol', 'supported_reasoning_levels': ['medium'],
                             'additional_speed_tiers': ['priority', 'ultrafast']}]}

    def live_reply(peer, _stop):
        chunks = sse_chunks('live speed reply')
        peer.send_response(200)
        peer.send_header('Content-Type', 'text/event-stream')
        peer.send_header('Content-Length', str(sum(map(len, chunks))))
        peer.end_headers()
        peer.wfile.write(chunks[0])
        peer.wfile.flush()
        if release.wait(6):
            peer.wfile.write(chunks[1])
            peer.wfile.flush()

    g.turns = [live_reply, 'standard speed reply', 'ultrafast reply']
    args = [g.binary, 'chat', '--no-session', '--tools', 'none', '--skills', 'none']
    tty = Terminal(g.binary, args, {**g.env, 'NO_COLOR': '1'}, g.root, rows=30, cols=140)
    try:
        tty.expect_idle()
        assert g.catalog_gets == 0
        tty.send(b'/fast\r')
        tty.expect('Fast mode enabled.')
        assert g.catalog_gets == 1 and not g.requests
        tty.send(b'first speed request\r')
        tty.expect('live speed reply')
        tty.send(b'/fast\r')
        tty.expect('Fast mode disabled for the next request.')
        release.set()
        tty.expect_idle()
        tty.send(b'standard request\r')
        tty.expect('standard speed reply')
        tty.expect_idle()
        tty.send(b'/ultrafast\r')
        tty.expect('Ultrafast mode enabled.')
        tty.send(b'ultrafast request\r')
        tty.expect('ultrafast reply')
        tty.expect_idle()
        tty.send(b'/quit\r')
        tty.finish()
    finally:
        release.set()
        tty.close()
    assert g.catalog_gets == 1
    assert [row.get('service_tier') for row in g.requests] == ['priority', None, 'ultrafast'], g.requests
    assert all(row['model'] == 'gpt-6.2-sol' and row['reasoning']['effort'] == 'medium' for row in g.requests)

# Go's public OpenAI Responses API receives reasoning.mode=pro, not the
# OAuth route. Turning the option off must omit that wire field again.
with tempfile.TemporaryDirectory(prefix='pro-mode-chat-') as temp:
    root = Path(temp)
    server = ResponsesServer()
    try:
        config = write_config(root, server.port)
        data = config.read_text().replace('fixture-responses', 'gpt-5.6-sol')
        config.write_text(data)
        server.set_script([(200, 'text/event-stream', good_sse())] * 2)
        binary = str(Path(sys.argv[1]).resolve())
        args = [binary, '--config', str(config), 'chat', '--no-session', '--tools', 'none',
                '--skills', 'none', '-p', PROVIDER]
        tty = Terminal(binary, args, {**child_env(root), 'TERM': 'xterm-256color', 'NO_COLOR': '1'}, root,
                       rows=30, cols=140)
        try:
            tty.expect_idle()
            tty.send(b'/pro on\r')
            tty.expect('Pro mode: on')
            tty.send(b'/fast\r')
            tty.expect('Fast mode enabled.')
            assert not server.requests
            tty.send(b'first pro request\r')
            tty.expect(ANSWER)
            tty.expect_idle()
            tty.send(b'/pro off\r')
            tty.expect('Pro mode: off')
            tty.send(b'plain reasoning request\r')
            tty.expect_idle()
            tty.send(b'/quit\r')
            tty.finish()
        finally:
            tty.close()
        first, second = [json.loads(req['body']) for req in server.requests]
        assert first.get('service_tier') == 'priority', first
        assert first['reasoning'].get('mode') == 'pro', first
        assert 'mode' not in second['reasoning'], second
    finally:
        server.close()

print('OK: catalog-backed Fast/Ultrafast and public OpenAI Pro controls affect only subsequent requests')
