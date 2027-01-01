"""Run with python3 -B tests/ask/test_spinner_ask.py ./term-llm."""
from ask_driver import Ask

with Ask(tty=True, start=1.6, gap=.02, turns=[['Ready']], config_suffix='theme: {spinner: "#123456"}\n') as s:
    s.expect('Thinking 1s')
    s.expect('Thinking')
    assert 'Ready' not in s.text and b'38;2;18;52;86m' in s.stdout
    assert s.finish() == 0 and s.text.endswith('Ready\n'), s.text
    assert b'\x1b[2K' in s.stdout[s.stdout.rfind(b'Thinking'):]

with Ask(tty=True, start=.05, gap=1.48, turns=[['First ', 'second']]) as s:
    s.expect('First')
    s.expect('Thinking')
    assert 'second' not in s.text
    s.expect('First second')
    assert s.finish() == 0 and s.text.endswith('First second\n'), s.text

with Ask(tty=True, start=6) as s:
    s.expect('Thinking')
    s.send(b'\x1b')
    assert s.finish(timeout=2) == 130 and len(s.requests) == 1
    assert s.stdout.rfind(b'\x1b[?25h') > s.stdout.rfind(b'Thinking')

for args, env, tty in [(['--no-spinner'],{},True), ([],{'TERM_LLM_NO_SPINNER':'yes'},True),
                       ([],{'CI':'1'},True), (['--text'],{},True), (['--json'],{},True), ([],{},False)]:
    with Ask(args=args, tty=tty, env=env, start=1.16, gap=.01, turns=[['Ready']]) as s:
        assert s.finish() == 0 and 'Ready' in s.text, s.text
        assert 'Thinking' not in s.text and b'Thinking' not in s.stderr
        if not tty: assert s.stdout == b'Ready\n' and not s.stderr
print('OK: delayed ask, midstream stall, colour, cancellation and suppression')
