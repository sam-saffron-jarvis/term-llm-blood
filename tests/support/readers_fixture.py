"""Workspace reader helpers layered on the disposable installed team chat fixture."""

from contextlib import contextmanager
from dataclasses import dataclass
import json
import re
import secrets

from chat_driver import _visible
from chat_session_fixture import Screen
from teams_fixture import MODEL, STARTUP_PROMPT, TeamsFixture, result


READERS = {'read_file', 'glob', 'grep'}
WORKSPACE = 'repo'


class Transcript(Screen):
    """Capture approval and chat frames without matching raw control codes."""

    def __init__(self, rows, cols):
        super().__init__(rows, cols)
        self.writes = []

    def feed(self, text):
        self.writes.append(text)
        super().feed(text)

    def visible_history(self):
        return _visible(''.join(self.writes).encode())


class ReadersFixture(TeamsFixture):
    @contextmanager
    def launch(self, *flags, rows=36, cols=144):
        try:
            with super().launch(*flags, rows=rows, cols=cols) as tty:
                tty.frame = Transcript(rows, cols)
                yield tty
        except AssertionError as exc:
            with self._changed:
                errors = tuple(self._errors)
            if errors:
                raise AssertionError(('loopback peer rejected traffic', errors)) from exc
            raise


def opt_in(tty, fixture):
    tty.expect(STARTUP_PROMPT)
    screen = tty.screen()
    assert all(name in screen for name in (*READERS, 'spawn_agent', 'continue_agent', 'swarm_run')), screen
    assert fixture.posts == 0, 'inference before session opt-in'
    tty.send(b'y')
    tty.expect_idle(timeout=5)
    assert fixture.posts == 0, 'inference on session opt-in alone'


def approve(tty, fixture, name, args, expected_posts):
    """Require concrete trusted disclosure, then approve only the current call."""
    title, hint = f'Allow {name}?', 'y/n (Esc denies)'
    tty.expect(title, timeout=8)
    tty.expect(hint, timeout=3)
    shown = tty.screen().rsplit(title, 1)[1].split(hint, 1)[0]
    arguments, separator, scope = shown.partition('Scope:')
    assert separator and 'Arguments:' in arguments, shown
    lines = [line[2:] for line in arguments.splitlines() if line.startswith('| ')]
    assert json.loads(''.join(lines)) == (args() if callable(args) else args), shown
    assert all(name in scope for name in READERS), scope
    assert re.search(r'\brepo\b', scope) and 'provider' in scope.lower(), scope
    assert 'chatgpt' in scope.lower() or 'pinned' in scope.lower(), scope
    tty.read(.15)
    assert fixture.posts == expected_posts, (name, 'worker traffic before approval', fixture.posts)
    tty.send(b'y')


def last_user(body):
    return next(item['content'] for item in reversed(body['input']) if item.get('role') == 'user')


def pinned(body):
    assert body['model'] == MODEL.removesuffix('-medium'), body['model']
    assert body['reasoning']['effort'] == 'medium' and body['stream'] is True, body


def calls(*specs):
    """Emit a synthetic Responses round with one or more indexed function calls."""
    items = [dict(type='function_call', id='item_' + key, call_id=key, name=name,
                  arguments=json.dumps(args, separators=(',', ':')), status='completed')
             for key, name, args in specs]
    assert items
    events = [dict(type='response.output_item.done', output_index=index, item=item)
              for index, item in enumerate(items)]
    events.append(dict(type='response.completed', response=dict(
        id='resp_' + specs[0][0], status='completed', output=items)))
    return events


def replay(body, spec):
    key, name, args = spec
    item, = (item for item in body['input'] if item.get('type') == 'function_call'
             and item.get('call_id') == key)
    assert item['name'] == name and json.loads(item['arguments']) == args, item
    return result(body, key)


def has_result(body, spec):
    return any(item.get('type') == 'function_call_output' and item.get('call_id') == spec[0]
               for item in body['input'])


@dataclass(frozen=True)
class Evidence:
    """Distinct filename, read-only line and grep-only line per assignment."""

    label: str
    filename: str
    read_nonce: str
    grep_nonce: str
    decoy_nonce: str

    @classmethod
    def make(cls, label):
        def fresh():
            return secrets.token_hex(10)

        return cls(label, f'notes/{label}-{fresh()}.txt', fresh(), fresh(), fresh())

    def install(self, cwd):
        selected = cwd / WORKSPACE / self.filename
        selected.parent.mkdir(parents=True, exist_ok=True)
        selected.write_text(f'heading\nread-proof {self.read_nonce}\n'
                            f'grep-proof-{self.label} {self.grep_nonce}\n', encoding='utf-8')
        # Same relative filename under the *wrong* cwd and a distinct sibling
        # that matches both search filters if the entire project is searched.
        for filename in (self.filename, f'notes/{self.label}-decoy.txt'):
            decoy = cwd / filename
            decoy.parent.mkdir(parents=True, exist_ok=True)
            decoy.write_text(f'heading\nread-proof {self.decoy_nonce}\n'
                             f'grep-proof-{self.label} {self.decoy_nonce}\n', encoding='utf-8')

    @property
    def glob_call(self):
        return (self.label + '-glob', 'glob', {'pattern': f'notes/{self.label}-*.txt'})

    @property
    def grep_call(self):
        return (self.label + '-grep', 'grep', {'pattern': 'grep-proof-' + self.label,
                                             'include': '*.txt', 'context_lines': 0})

    @property
    def read_call(self):
        return (self.label + '-read', 'read_file', {'path': self.filename,
                                                  'start_line': 2, 'end_line': 2})

    def check_glob(self, body):
        output = replay(body, self.glob_call)
        assert self.filename in output and 'decoy.txt' not in output, output
        assert self.read_nonce not in output and self.grep_nonce not in output, output

    def check_grep(self, body):
        output = replay(body, self.grep_call)
        assert self.filename in output and self.grep_nonce in output, output
        assert self.decoy_nonce not in output and self.read_nonce not in output, output
        return output.split(f'grep-proof-{self.label} ', 1)[1].split()[0]

    def check_read(self, body):
        output = replay(body, self.read_call)
        assert output == f'2: read-proof {self.read_nonce}', output
        return output.split()[-1]
