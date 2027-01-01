#!/usr/bin/env python3
"""Run the black-box CLI tests in parallel against a built term-llm.

    scripts/test.py                          every test
    scripts/test.py tests/proxy              one area
    scripts/test.py tests/ask/test_ask.py    one file, output streamed
    scripts/test.py -k bedrock -j 4          name filter
    scripts/test.py --bin /path/to/term-llm  another binary

A test is an executable script that takes the absolute CLI path as its first
argument. This runner supplies the import path for tests/support and a
symlink-free TMPDIR: the CLI rejects profile roots reached through a symlink,
and the default macOS temporary directory is behind one.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time

ROOT = Path(__file__).resolve().parents[1]
TESTS = ROOT / 'tests'


def collect(targets, match):
    files = []
    for target in targets or [TESTS]:
        target = Path(target).resolve()
        if target.is_dir():
            files += target.rglob('test_*.py')
        elif target.is_file() and target.suffix == '.py':
            files.append(target)
        else:
            sys.exit(f'no such test: {target}')
    return [f for f in sorted(set(files)) if not match or match in f.stem]


def stop(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass
    process.wait()


def run(path, binary, env, limit, log):
    started = time.monotonic()
    with open(log, 'wb') if log else open(os.devnull, 'wb') as sink:
        out = sink if log else None
        process = subprocess.Popen([sys.executable, '-B', path, binary], cwd=ROOT, env=env,
                                   stdin=subprocess.DEVNULL, stdout=out, stderr=out, start_new_session=True)
        try:
            code = process.wait(limit)
        except subprocess.TimeoutExpired:
            code = 'timeout'
            stop(process)
        except BaseException:
            stop(process)
            raise
    return code, time.monotonic() - started


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('targets', nargs='*', help='test files or directories (default: tests/)')
    parser.add_argument('--bin', default=ROOT / 'term-llm', type=Path, help='CLI under test (default: ./term-llm)')
    parser.add_argument('-k', dest='match', help='only tests whose file name contains this text')
    parser.add_argument('-j', dest='jobs', type=int, default=max(1, (os.cpu_count() or 2) - 2))
    parser.add_argument('--timeout', type=float, default=120, help='seconds per test')
    parser.add_argument('--json', type=Path, help='write {test: exit status} here')
    args = parser.parse_args()
    binary = args.bin.resolve()
    if not os.access(binary, os.X_OK):
        sys.exit(f'{binary} is not executable; run make build')
    files = collect(args.targets, args.match)
    if not files:
        sys.exit('no tests matched')

    temp = Path(tempfile.mkdtemp(prefix='tl-', dir='/tmp')).resolve()
    modules = [TESTS / 'support', TESTS / 'parity', *sorted({f.parent for f in TESTS.rglob('test_*.py')})]
    env = dict(os.environ, TMPDIR=str(temp), PYTHONPATH=os.pathsep.join(map(str, modules)))
    results = {}
    try:
        if len(files) == 1:
            code, _ = run(files[0], binary, env, args.timeout, None)
            results[str(files[0].relative_to(ROOT))] = code
        else:
            (temp / 'logs').mkdir()
            with ThreadPoolExecutor(args.jobs) as pool:
                pending = {pool.submit(run, f, binary, env, args.timeout, temp / 'logs' / f'{f.stem}.log'): f
                           for f in files}
                for done in as_completed(pending):
                    path = pending[done]
                    code, seconds = done.result()
                    results[str(path.relative_to(ROOT))] = code
                    if code != 0:
                        lines = (temp / 'logs' / f'{path.stem}.log').read_text(errors='replace').strip().splitlines()
                        print(f'FAIL {path.relative_to(ROOT)} [{code}, {seconds:.1f}s] {lines[-1][:200] if lines else ""}', flush=True)
        failed = sum(code != 0 for code in results.values())
        print(f'{len(results) - failed} passed, {failed} failed')
        if args.json:
            args.json.write_text(json.dumps(results, indent=1, sort_keys=True) + '\n')
    finally:
        shutil.rmtree(temp, ignore_errors=True)
    return 1 if failed else 0


if __name__ == '__main__':
    sys.exit(main())
