"""Disposable PTY and independent unified patch verifier for builder chat tests."""

from contextlib import contextmanager
import json
from pathlib import Path, PurePosixPath
import re

from readers_fixture import (ReadersFixture, READERS, WORKSPACE, calls, has_result, last_user,
                        opt_in, pinned, replay)


WRITERS = {'edit_file', 'write_file'}
TEST_PREFIX = 'python3 '


class BuildersFixture(ReadersFixture):
    """Use the workspace reader isolated home and fake provider for build worker scenarios."""

    @contextmanager
    def launch(self, *flags, **options):
        self.build_roots = set()
        with super().launch(*flags, **options) as tty:
            self.chat_pid = tty.pid
            yield tty

    def track_scratch(self, expected):
        # Inspect only the fixture's own chat process while its worker(s) are
        # waiting on this mock response. Do not scan other processes or /tmp.
        roots = set()
        for fd in Path(f'/proc/{self.chat_pid}/fd').iterdir():
            try:
                target = str(fd.readlink())
            except FileNotFoundError:
                continue
            match = re.fullmatch(r'(/tmp/term-build-[A-Za-z0-9]{6})/workspace', target)
            if match:
                roots.add(Path(match[1]))
        assert len(roots) == expected, ('unexpected number of private build roots', len(roots), expected)
        with self._changed:
            self.build_roots.update(roots)


def approve_build(tty, fixture, name, args, expected_posts, *, decision=b'y', tools=()):
    """Check trusted scope and untouched provider before responding to the modal."""
    title, hint = f'Allow {name}?', 'y/n (Esc denies)'
    tty.expect(title, timeout=8)
    tty.expect(hint, timeout=3)
    shown = tty.screen().rsplit(title, 1)[1].split(hint, 1)[0]
    arguments, separator, scope = shown.partition('Scope:')
    assert separator and 'Arguments:' in arguments, shown
    lines = [line[2:] for line in arguments.splitlines() if line.startswith('| ')]
    assert json.loads(''.join(lines)) == args, shown
    assert 'isolated build' in scope.lower() and args['cwd'] in scope, scope
    if tools:
        assigned = re.findall(r'^> (\d+): (.+)$', scope, re.MULTILINE)
        count = len(args['agents']) if name == 'swarm_run' else 1
        assert [number for number, _ in assigned] == [str(i) for i in range(1, count + 1)], scope
        disclosed = set(tools)
        if 'shell' in disclosed:
            disclosed.remove('shell')
            disclosed.add('shell (approved test only)')
        assert all(set(offered.split(', ')) == disclosed for _, offered in assigned), scope
    if 'test_command' in args:
        assert args['test_command'] in scope, scope
    else:
        assert 'shell disabled' in scope.lower(), scope
    tty.read(.15)
    assert fixture.posts == expected_posts, (name, 'worker traffic before approval', fixture.posts)
    tty.send(decision)
    return scope


def scratch_empty(fixture):
    """Check that private build workspace artifacts did not survive completion."""
    leaked = sum(path.exists() for path in fixture.build_roots)
    assert not leaked, ('private build roots remain', leaked)
    assert not list(Path(fixture.env['TMPDIR']).iterdir()), 'fixture tmp directory not empty'


HUNK = re.compile(rb'@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@(?: .*)?\n')
NO_LF = b'\\ No newline at end of file\n'


def _lf_lines(content):
    # Only LF is a line boundary in a unified diff. In particular keep CRs
    # and other control bytes so the replay is a byte-for-byte check.
    pieces = content.split(b'\n')
    return [part + b'\n' for part in pieces[:-1]] + ([pieces[-1]] if pieces[-1] else [])


def _path(label, prefix):
    assert label.startswith(prefix), label
    name = label[len(prefix):].decode('utf-8')
    path = PurePosixPath(name)
    assert path.parts and path.as_posix() == name and not path.is_absolute(), label
    assert all(not part.startswith('.') for part in path.parts), label
    return name


def replay_patch(patch, original):
    """Replay bounded unified text diffs with strict ranges and old-byte matching.

    The result is a new path->bytes map; the input is untouched. No subprocess,
    diff producer, native verifier, or permissive fuzzy patch application is used.
    """
    assert isinstance(patch, str), patch
    lines = _lf_lines(patch.encode('utf-8'))
    assert not lines or lines[-1].endswith(b'\n'), 'truncated patch line'
    result = original.copy()
    seen = set()
    pos = 0
    while pos < len(lines):
        git_path = None
        new_mode = False
        if lines[pos].startswith(b'diff --git '):
            labels = lines[pos][len(b'diff --git '):-1].split(b' ')
            assert len(labels) == 2, labels
            git_path = _path(labels[0], b'a/')
            assert _path(labels[1], b'b/') == git_path, labels
            pos += 1
            if pos < len(lines) and lines[pos] == b'new file mode 100644\n':
                new_mode = True
                pos += 1
            if new_mode and (pos == len(lines) or not lines[pos].startswith(b'--- ')):
                assert git_path not in seen and git_path not in original, git_path
                seen.add(git_path)
                result[git_path] = b''
                continue

        assert pos + 2 < len(lines), 'truncated patch section'
        before, after = lines[pos:pos + 2]
        assert before.startswith(b'--- ') and after.startswith(b'+++ '), (before, after)
        name = _path(after[4:-1], b'b/')
        assert name not in seen and git_path in (None, name), name
        seen.add(name)
        new = before == b'--- /dev/null\n'
        if new:
            assert name not in original, name
            old = []
        else:
            assert _path(before[4:-1], b'a/') == name and name in original and not new_mode, name
            old = _lf_lines(original[name])
        pos += 2
        offset = 0
        output = []
        assert HUNK.fullmatch(lines[pos]), lines[pos]
        while pos < len(lines) and (hunk := HUNK.fullmatch(lines[pos])):
            pos += 1
            first_old, count_old, first_new, count_new = [int(n or 1) for n in hunk.groups()]
            start = first_old - bool(count_old)
            assert offset <= start <= len(old), hunk[0]
            output.extend(old[offset:start])
            offset = start
            assert first_new - bool(count_new) == len(output), hunk[0]
            while count_old or count_new:
                assert pos < len(lines), 'truncated patch hunk'
                mark, content = lines[pos][:1], lines[pos][1:]
                assert mark in (b' ', b'-', b'+'), lines[pos]
                pos += 1
                if pos < len(lines) and lines[pos] == NO_LF:
                    content = content[:-1]
                    pos += 1
                if mark != b'+':
                    assert count_old > 0 and offset < len(old) and old[offset] == content, (name, offset)
                    count_old -= 1
                    offset += 1
                if mark != b'-':
                    assert count_new > 0, hunk[0]
                    count_new -= 1
                    output.append(content)
        output.extend(old[offset:])
        assert all(line.endswith(b'\n') for line in output[:-1]), name
        result[name] = b''.join(output)
    return result


def workspace_bytes(path):
    return {item.relative_to(path).as_posix(): item.read_bytes()
            for item in path.rglob('*') if item.is_file()}
