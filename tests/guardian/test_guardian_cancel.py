from guardian_fixture import Guard, SHELL, DENY

with Guard(calls=[SHELL,SHELL],verdicts=['STALL',DENY],tools='shell') as g:
    t=g.start()
    try:
        t.expect(' · auto · ');t.send(b'Append x to count.txt\r')
        t.expect('Guardian · shell');assert len(g.reviews)==1
        t.send(b'\x1b');t.expect('Cancelled');g.release.set()
        t.send(b'Check the count file but do not change it\r')
        t.expect('FINISHED');t.expect_idle();t.send(b'/quit\r');t.finish()
    finally:t.close()
    assert len(g.reviews)==2 and len(g.main)==3
    assert not (g.root/'count.txt').exists()
print('OK: Esc cancels stalled review; late allow ignored, next request reviewed separately')
