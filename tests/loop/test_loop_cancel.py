#!/usr/bin/env python3
"""Cancel a real Blood loop while its first Ollama SSE response is incomplete."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from queue import Empty, Queue
import signal
import subprocess
import sys
import tempfile
from threading import Lock, Thread


PROMPT = 'Wait for the synthetic completion condition.'
PARTIAL = 'A48 uncommitted assistant delta'
ROUTE = '/v1/chat/completions'
WAIT_REQUEST = 8
WAIT_EXIT = 3
WAIT_DISCONNECT = 2


def await_result(results, timeout, description):
    try:
        result = results.get(timeout=timeout)
    except Empty as exc:
        raise AssertionError(description) from exc
    if isinstance(result, Exception):
        raise AssertionError(description) from result
    return result


def run(binary):
    requests = []
    requests_lock = Lock()
    started = Queue()
    disconnected = Queue()

    class Server(ThreadingHTTPServer):
        # Join handler threads on close; every socket operation has a deadline.
        daemon_threads = False

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'
        timeout = WAIT_REQUEST + WAIT_EXIT + WAIT_DISCONNECT

        def log_message(self, *_):
            pass

        def _record(self):
            with requests_lock:
                requests.append((self.command, self.path))
                return len(requests)

        def do_GET(self):
            self._record()
            self.send_error(404)

        def do_POST(self):
            if self._record() != 1 or self.path != ROUTE:
                self.send_error(503)
                return
            try:
                size = int(self.headers['Content-Length'])
                assert 0 < size <= 128 * 1024, size
                raw = self.rfile.read(size)
                assert len(raw) == size, 'incomplete fixture request'
                request = json.loads(raw)
                assert request['model'] == 'fixture', request
                assert request['stream'] is True, request
                assert not request.get('tools'), request
                messages = [msg for msg in request['messages'] if msg['role'] != 'system']
                assert messages == [{'role': 'user', 'content': PROMPT}], messages

                delta = {'choices': [{'index': 0, 'finish_reason': None,
                                      'delta': {'role': 'assistant', 'content': PARTIAL}}]}
                first = b'data: ' + json.dumps(delta).encode('utf-8') + b'\n\n'
                self.send_response(200)
                self.send_header('Content-Type', 'text/event-stream')
                self.send_header('Content-Length', str(len(first) + 100))
                self.send_header('Connection', 'close')
                self.end_headers()
                self.wfile.write(first)
                self.wfile.flush()
            except Exception as exc:
                started.put(exc)
                return

            # Leave both HTTP and SSE unfinished. Only the client can end this
            # transfer; cleanup kills the child if the assertion path fails.
            started.put(True)
            try:
                assert self.connection.recv(1) == b'', 'unexpected data after request'
            except ConnectionResetError:
                disconnected.put(True)
            except Exception as exc:
                disconnected.put(exc)
            else:
                disconnected.put(True)

    with tempfile.TemporaryDirectory(prefix='a48-cancel-', dir='/tmp') as root:
        root = Path(root)
        env = {}
        for key in ('HOME', 'XDG_CONFIG_HOME', 'XDG_DATA_HOME', 'XDG_STATE_HOME',
                    'XDG_CACHE_HOME', 'XDG_RUNTIME_DIR', 'XDG_CONFIG_DIRS',
                    'XDG_DATA_DIRS', 'TMPDIR'):
            path = root / key
            path.mkdir(mode=0o700)
            env[key] = str(path)
        env.update(LC_ALL='C.UTF-8', TERM='dumb', TERM_LLM_SKIP_UPDATE_CHECK='1')
        work = root / 'work'
        work.mkdir()
        done = work / 'done.txt'
        done.write_text('pending\n', encoding='utf-8')
        config = Path(env['XDG_CONFIG_HOME']) / 'term-llm' / 'config.yaml'
        config.parent.mkdir(mode=0o700)

        with Server(('127.0.0.1', 0), Handler) as server:
            config.write_text(
                'default_provider: ollama\ntools:\n  enabled: []\n'
                'providers:\n  ollama:\n    type: ollama\n    model: fixture\n'
                f'    base_url: http://127.0.0.1:{server.server_port}\n',
                encoding='utf-8',
            )
            thread = Thread(target=server.serve_forever, kwargs={'poll_interval': 0.05})
            thread.start()
            try:
                argv = [str(binary), 'loop', '-p', 'ollama:fixture', '--no-session', '--no-search',
                        '--max', '3', '--done-file', 'done.txt:COMPLETE', PROMPT]
                with subprocess.Popen(argv, cwd=work, env=env, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      start_new_session=True) as child:
                    try:
                        try:
                            await_result(started, WAIT_REQUEST, 'no valid first partial SSE response')
                        except AssertionError as exc:
                            if child.poll() is not None:
                                output = child.communicate(timeout=WAIT_EXIT)
                                raise AssertionError(f'loop exited before partial SSE: {output!r}') from exc
                            raise
                        assert child.poll() is None, 'loop exited before cancellation'
                        assert disconnected.empty(), 'SSE transfer ended before cancellation'
                        child.send_signal(signal.SIGINT)
                        try:
                            stdout, stderr = child.communicate(timeout=WAIT_EXIT)
                        except subprocess.TimeoutExpired as exc:
                            raise AssertionError('loop did not exit promptly on SIGINT') from exc
                        await_result(disconnected, WAIT_DISCONNECT, 'canceled SSE socket stayed open')
                        assert child.returncode == 0, (child.returncode, stdout, stderr)
                    finally:
                        if child.poll() is None:
                            child.kill()
                            child.wait(timeout=WAIT_EXIT)
            finally:
                server.shutdown()
                thread.join()

        # Check after shutdown and handler join so even a concurrent retry is counted.
        assert requests == [('POST', ROUTE)], requests
        assert stdout == b'', stdout
        progress = stderr.lower()
        assert b'[loop] iteration 1/3' in progress.splitlines(), stderr
        assert not any(token in progress for token in (
            b'iteration 2', b'iteration 3', b'completed', b'failed', b'done condition met',
            b'max iterations', PARTIAL.lower().encode('utf-8'),
        )), stderr
        assert done.read_text(encoding='utf-8') == 'pending\n'


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit('usage: test_loop_cancel.py /absolute/path/to/blood-term-llm')
    run(Path(sys.argv[1]))
    print('OK: SIGINT closed incomplete SSE without committing a reply or retrying')
