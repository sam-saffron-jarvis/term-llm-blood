"""Reject unsupported proxy shard counts and check the single-reactor control."""
import json
import socket
import subprocess
import sys

from proxy_fixture import Proxy


def reject_bad_counts(p):
    for value in ('0', '3', '16', '-1'):
        p.env['TERM_PROXY_SHARDS'] = value
        result = p.cli('--port', str(p.port), '--auth', 'bearer',
                       '--admin-token-file', p.af, '--config', p.cfg,
                       '--state-dir', p.root / 'state')
        assert result.returncode > 0, (value, result.returncode)
        assert 'shard' in result.stderr.lower(), (value, 'missing shard diagnostic')
        assert 'listening on' not in result.stderr.lower(), (value, 'started listening')


def main(binary):
    p = Proxy(binary)
    try:
        reject_bad_counts(p)
        # If startup attempts to listen first, a collision masks the shard error.
        # Check the diagnostic under both conditions without racing a connect probe.
        with socket.socket() as blocker:
            blocker.bind(('127.0.0.1', p.port))
            blocker.listen()
            reject_bad_counts(p)

        p.env["TERM_PROXY_SHARDS"] = "1"  # Explicit reference mode; native default tested in test_default_volume.py.
        p.env['TERM_PROXY_BENCH'] = '1'
        p.start()  # The fixture makes a successful /healthz request.
        p.state()  # Also exercise an admin request.
        p.proc.terminate()
        try:
            output, _ = p.proc.communicate(timeout=6)
        except subprocess.TimeoutExpired:
            p.proc.kill()
            p.proc.communicate()
            raise
        reports = [line[4:] for line in output.splitlines() if line.startswith(b'P29:')]
        assert len(reports) == 1, 'expected one P29 report on graceful shutdown'
        counts = json.loads(reports[0])
        assert isinstance(counts, list) and len(counts) == 1, counts
        assert type(counts[0]) is int and counts[0] >= 2, counts
    finally:
        p.__exit__()


if __name__ == '__main__':
    main(sys.argv[1])
