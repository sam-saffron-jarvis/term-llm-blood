"""Avoid approving commands scrolled off the top of a short terminal."""
from selector_driver import Session, ITEMS
with Session(cols=34, rows=8, stdout_pipe=True) as s:
    s.expect('> wc -l orders.txt')
    s.send('j')
    s.expect('> wc -l < orders.txt')
    s.send('\r')
    assert s.finish() == 0 and s.stdout == b'5\n'
with Session(cols=20, rows=6, items=[dict(ITEMS[0], command='echo ' + 'x'*190)], stdout_pipe=True) as s:
    assert s.finish() != 0 and not s.stdout
    assert 'too small' in s.text
print('OK: short TTY')
