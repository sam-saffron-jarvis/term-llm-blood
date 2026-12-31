"""Default serve proxy uses native HTTP, as reported on graceful shutdown."""

import json
import subprocess
import sys

from proxy_fixture import Proxy


def check():
    p = Proxy(sys.argv[1])
    p.env.pop('TERM_PROXY_NATIVE', None)
    p.env.pop('TERM_PROXY_SHARDS', None)
    p.env['TERM_PROXY_BENCH'] = '1'
    with p:
        token = p.issue()['token']
        body = {'model': 'tiny', 'messages': [{'role': 'user', 'content': 'test'}]}
        status, reply = p.api('POST', '/local/chat/completions', body, token=token)
        assert status == 200, ('chat', status)
        assert reply == {'echo': body}, 'unexpected chat response'
        p.discovery(token)
        status, models = p.api('GET', '/local/models', token=token)
        assert status == 200, ('models', status)
        assert models == {'data': [{'id': 'tiny'}]}, 'unexpected model metadata'

        p.proc.terminate()
        try:
            output, _ = p.proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            p.proc.kill()
            p.proc.communicate()
            raise AssertionError('default proxy did not shut down after SIGTERM') from None
        assert p.proc.returncode == 0, p.proc.returncode

        lines = output.splitlines()
        assert not any(line.startswith(b'P29:') for line in lines), 'legacy shard report'
        native = [line[4:] for line in lines if line.startswith(b'P30:')]
        assert len(native) == 1, ('native reports', len(native))
        counts = json.loads(native[0])
        assert isinstance(counts, list) and counts, 'missing native counts'
        assert all(type(count) is int and count > 0 for count in counts), counts


if __name__ == '__main__':
    check()
    print('OK: default proxy reports native HTTP counts on shutdown')
