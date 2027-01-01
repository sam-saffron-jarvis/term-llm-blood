from guardian_fixture import Guard

for toggle_count in [1,2]:
    with Guard(agent='developer') as g:
        t=g.start()
        try:
            t.expect(' · auto · ')
            for i in range(toggle_count):
                # The mode notice covers the footer first (Go handlers.go:236-244).
                t.send(b'\x1b[Z');t.expect(('Auto' if i else 'Prompt')+' approval mode enabled.')
            t.send(b'Write plum to out.txt\r')
            if toggle_count==1:
                t.expect('y/n');t.send(b'n')
            t.expect('FINISHED');t.expect_idle();t.send(b'/quit\r');t.finish()
        finally:t.close()
        assert len(g.reviews)==toggle_count-1
        assert (g.root/'out.txt').exists()==(toggle_count==2)
print('OK: Shift+Tab switches approval while idle, prompt and reviewed execution')
