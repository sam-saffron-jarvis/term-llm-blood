from info_viewer_driver import Info
for value in (None, '', 'xterm-256color'):
    with Info(env={'TERM':value},parts=['Works on a PTY.']) as s:
        s.open()
        s.expect('Works on a PTY.')
        s.leave()
        s.send('q')
        assert s.finish()==0 and not s.stdout
print('OK: Info with unset, empty and normal TERM')
