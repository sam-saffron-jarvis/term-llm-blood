from info_viewer_driver import Info
with Info(parts=['\n\n'.join(f'Line {i:02}' for i in range(40))], rows=12) as s:
    s.open()
    s.expect('q/Esc/Enter to exit')
    assert b'\x1b[?1006h' in s.raw
    s.send('g')
    s.expect('Line 00')
    s.send(b'\x1b[<65;10;6M' * 2)
    s.expect('Line 06')
    s.send(b'\x1b[<64;10;6M' * 2)
    s.expect('Line 00')
    s.leave()
    assert b'\x1b[?1006l' in s.raw
    s.send('q')
    assert s.finish()==0 and not s.stdout
