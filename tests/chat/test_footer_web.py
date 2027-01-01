"""Go shows search mode separately from locally selected tools."""
from footer_fixture import Footer


for args, search, expected in [
    ((), None, 'fixture · web'),
    (('--tools', 'read_file'), True, 'fixture · web · tools:read_file'),
    (('--tools', 'read_file'), False, 'fixture · tools:read_file'),
]:
    with Footer(cols=100, rows=16, args=args, model='fixture', color=False, search=search) as chat:
        frame = chat.wait(lambda view: view.visible and 'Type a message' in view.lines[-3])
        assert frame.status == expected, frame.lines
        assert not chat.requests

print('OK: chat footer separates search mode from the selected local tool list')
