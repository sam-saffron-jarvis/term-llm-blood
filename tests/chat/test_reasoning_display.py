"""Reasoning visibility and mouse hit-testing in a real chat PTY."""

from time import monotonic

from chat_driver import Chat
from chat_session_fixture import Screen


COLS, ROWS = 100, 24
THOUGHT = 'private body: compare the two examples'
ANSWER = 'Short conclusion.'


def reasoning(text):
    return {'choices': [{'index': 0, 'delta': {'reasoning_content': text}}]}


def frame(chat):
    screen = Screen(ROWS, COLS)
    chat.read(0)
    screen.feed(chat.raw.decode(errors='replace'))
    return screen.text()


def wait_frame(chat, predicate, timeout=5):
    end = monotonic() + timeout
    while monotonic() < end:
        current = frame(chat)
        if predicate(current):
            return current
        chat.read(.025)
    raise AssertionError((current, chat.text[-1200:]))


def click_header(chat, snapshot, marker):
    row = next(i for i, line in enumerate(snapshot.splitlines(), 1) if line.startswith(marker))
    chat.send(f'\x1b[<0;2;{row}M\x1b[<0;2;{row}m')


def command(chat, spelling, notice):
    chat.send(spelling + '\r')
    chat.expect(notice)


def main():
    with Chat(turns=[[reasoning(THOUGHT), ANSWER]], gap=1.2, cols=COLS, rows=ROWS) as chat:
        command(chat, '/thinking raw', 'Raw reasoning is disabled.')
        chat.send('Compare examples\r')
        collapsed = wait_frame(chat, lambda f: '▸ Thought' in f and 'Thinking' in f and ANSWER not in f)
        assert THOUGHT not in collapsed
        click_header(chat, collapsed, '▸ Thought')
        wait_frame(chat, lambda f: '▾ Thought' in f and THOUGHT in f and ANSWER not in f)
        chat.expect(ANSWER)
        chat.expect_idle()
        expanded = wait_frame(chat, lambda f: '▾ Thought' in f and THOUGHT in f and ANSWER in f)
        click_header(chat, expanded, '▾ Thought')
        wait_frame(chat, lambda f: '▸ Thought' in f and THOUGHT not in f)
        command(chat, '/thinking', 'Reasoning display: expanded')
        wait_frame(chat, lambda f: '▾ Thought' in f and THOUGHT in f)
        command(chat, '/thinking', 'Reasoning display: off')
        wait_frame(chat, lambda f: 'Thought' not in f and THOUGHT not in f)
        chat.send('\x05')  # Ctrl+E is tool detail, not permission to override /thinking off.
        assert THOUGHT not in frame(chat)
        command(chat, '/thinking', 'Reasoning display: collapsed')
        wait_frame(chat, lambda f: '▸ Thought' in f and THOUGHT not in f)
        command(chat, '/thinking status', 'Reasoning display: status')
        wait_frame(chat, lambda f: 'Thought' not in f and THOUGHT not in f)
        command(chat, '/thinking auto', 'Reasoning display: collapsed')
        command(chat, '/thinking invalid', 'Usage: /thinking [off|status|collapsed|expanded|raw]')
        assert len(chat.requests) == 1 and THOUGHT not in str(chat.requests)
        assert chat.quit() == 0

    with Chat(config_suffix='reasoning:\n  chat:\n    display: status\n',
              turns=[[{'choices': [{'delta': {'reasoning_content': '**Comparing examples**\n\n' + THOUGHT,
                                               'reasoning_kind': 'summary'}}]}, ANSWER]],
              gap=.7, cols=COLS, rows=ROWS) as chat:
        chat.send('Compare in status mode\r')
        active = wait_frame(chat, lambda f: 'Comparing examples' in f.splitlines()[-1] and ANSWER not in f)
        assert THOUGHT not in active and '▸' not in active
        chat.expect(ANSWER)
        chat.expect_idle()
        assert THOUGHT not in frame(chat)
        assert chat.quit() == 0

    with Chat(config_suffix='reasoning:\n  raw: false\n  display: off\n  chat:\n    raw: true\n',
              turns=[[reasoning(THOUGHT), ANSWER]], cols=COLS, rows=ROWS) as chat:
        command(chat, '/reasoning raw', 'Reasoning display: raw visible')
        chat.send('Compare in raw mode\r')
        wait_frame(chat, lambda f: 'Raw thinking' in f and THOUGHT in f and ANSWER in f)
        chat.expect_idle()
        assert chat.quit() == 0


if __name__ == '__main__':
    main()
