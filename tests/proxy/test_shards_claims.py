"""The opt-in shutdown report counts request attempts across configured shards."""

import json
import subprocess
import sys

from proxy_fixture import Proxy


def check(binary, shards):
    p = Proxy(binary)
    p.env['TERM_PROXY_SHARDS'] = str(shards)
    p.env['TERM_PROXY_BENCH'] = '1'
    with p:
        token = p.issue()['token']
        # start() made one successful health request; issue() read state and
        # created a caller. Count those and the successful requests below.
        minimum = 3
        for _ in range(4):
            status, _ = p.api('GET', '/healthz', token='')
            assert status == 200, (shards, 'health', status)
            p.state()
            status, _ = p.api('GET', '/local/models', token=token)
            assert status == 200, (shards, 'models', status)
            minimum += 3

        p.proc.terminate()
        try:
            output, _ = p.proc.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            p.proc.kill()
            p.proc.communicate()
            raise AssertionError(f'{shards} shards did not shut down after SIGTERM') from None
        assert p.proc.returncode == 0, (shards, p.proc.returncode)

        # The fixture combines stderr and stdout in one pipe.
        reports = [line[4:] for line in output.splitlines() if line.startswith(b'P29:')]
        assert len(reports) == 1, (shards, len(reports))
        counts = json.loads(reports[0])
        assert isinstance(counts, list) and len(counts) == shards, shards
        assert all(type(count) is int and count >= 0 for count in counts), shards
        # Kernel dispatch can leave some shards idle; extra attempts are OK.
        assert sum(counts) >= minimum, (shards, counts, minimum)


if __name__ == '__main__':
    for shards in (2, 8):
        check(sys.argv[1], shards)
    print('OK: one shutdown count array for both 2 and 8 shards')
