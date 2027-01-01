#!/usr/bin/env python3
"""Native agy-bin releases ACP before Blood reviews and dispatches a tool."""
import shutil
import sys
from pathlib import Path

from chatgpt_driver import GPT
from guardian_fixture import ALLOW, DENY

MODEL = 'gemini-4-neon-high'
PROMPT = 'PROPOSE append x once to count.txt and report success'
COMMAND = 'printf x >> count.txt; printf AGY_%s TOOL_RAN'
RECEIPT = 'AGY_TOOL_RAN'


def install_peer(bindir):
    # Reuse the SDK peer's exact session, selection, permission and MCP roundtrip.
    # Write only the private fixture, adding observations to both ACP turns.
    source = (Path(__file__).resolve().parents[1] / 'support' / 'acp_sdk_peer.py').read_text(encoding='utf-8')
    edits = {
        "            log('permission')": (
            "            log('permission')\n"
            "            (root / 'proposal-pid').write_text(str(os.getpid()))"
        ),
        'printf x >> count.txt': COMMAND,
        "            log('receipt')": (
            "            log('receipt')\n"
            "            (root / 'replayed').write_text(text, encoding='utf-8')"
        ),
    }
    for before, after in edits.items():
        assert source.count(before) == 1, 'SDK peer contract changed'
        source = source.replace(before, after, 1)
    peer = bindir / 'agy'
    peer.write_text(source, encoding='utf-8')
    peer.chmod(0o700)


def check(binary, case, verdict, receipt):
    with GPT() as g:
        bindir = g.root / 'bin'
        bindir.mkdir()
        exe = bindir / 'term-llm'
        shutil.copyfile(binary, exe)  # No SDK/helper alongside the CLI or in PATH.
        exe.chmod(0o700)
        g.binary = str(exe)
        install_peer(bindir)
        target = g.root / 'count.txt'
        g.token = 'synthetic-review-token-1234'
        g.config.write_text(g.config.read_text(encoding='utf-8').replace('fake-test-only', g.token) + f'''
agents:
  preferences:
    developer:
      provider: agy-bin
      model: {MODEL}
      allowed_models: ['agy-bin:{MODEL}']
''', encoding='utf-8')
        origin = f'http://127.0.0.1:{g.server.server_port}'
        g.env.update(PATH=str(bindir), TMPDIR=str(g.root), SECRET_FOR_TEST='synthetic-canary',
                     http_proxy=origin, https_proxy=origin, all_proxy=origin, no_proxy='127.0.0.1',
                     TERM_LLM_SKIP_UPDATE_CHECK='1')
        for name in ('CACHE', 'DATA', 'STATE', 'RUNTIME'):
            directory = g.root / name.lower()
            directory.mkdir(mode=0o700)
            g.env[f'XDG_{name}' + ('_DIR' if name == 'RUNTIME' else '_HOME')] = str(directory)
        observed = []

        class Reviews(list):
            def append(self, request):
                pidfile = bindir / 'proposal-pid'
                pid = pidfile.read_text(encoding='ascii') if pidfile.exists() else ''
                observed.append((not target.exists(), pid.isdecimal() and not Path(f'/proc/{pid}').exists()))
                super().append(request)

        g.requests = Reviews()
        g.turns = [verdict]
        result = g.run('ask', '@developer', '--no-session', '--porcelain', '--no-spinner', '--no-search',
                       '--tools', 'shell', '--approval', 'auto', PROMPT, timeout=30)
        eventlog = bindir / 'events'
        events = eventlog.read_text(encoding='utf-8').splitlines() if eventlog.exists() else []
        assert result.returncode == 0 and result.stdout.strip() == b'FINISHED', (
            f'{case}: failed turn (exit {result.returncode}, fixture events {events})'
        )
        assert [e for e in events if e != 'clean'] == [
            'acp', MODEL, 'prompt', 'permission', 'acp', MODEL, 'prompt', 'receipt',
        ], f'{case}: unexpected ACP handoff or replay'
        assert observed == [(True, True)], f'{case}: action ran or ACP remained alive at review'
        review, = g.requests
        assert COMMAND in str(review).replace(r'\\u003e','>') and PROMPT in str(review) and not review.get('tools'), (
            f'{case}: Guardian did not review the original action without tools'
        )
        replay = (bindir / 'replayed').read_text(encoding='utf-8')
        _, assistant = replay.split('[replayed assistant]', 1)
        action, tool = assistant.split('[replayed tool]', 1)
        assert COMMAND in action and receipt in tool, f'{case}: missing replayed action or result'
        if case == 'allow':
            assert target.read_bytes() == b'x', 'approved action must execute exactly once'
        else:
            assert not target.exists(), f'{case}: denied action executed'


def main():
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        raise SystemExit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    for case, verdict, receipt in (
        ('allow', ALLOW, RECEIPT),
        ('deny', DENY, 'Error [PERMISSION_DENIED]: guardian denied this action:'),
        ('malformed', 'not a verdict', 'Error [PERMISSION_DENIED]: guardian could not review this action:'),
    ):
        check(Path(sys.argv[1]), case, verdict, receipt)
    print('OK: native ACP terminated before Guardian; allow once, deny and malformed never, receipt replayed')


if __name__ == '__main__':
    main()
