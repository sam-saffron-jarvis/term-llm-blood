#!/usr/bin/env python3
"""Yolo is command line only: it runs without review, and nothing else does."""

from classify_fixture import Proxy

# Each spelling runs the command without a terminal and without any reviewer.
for flags in (('--yolo',), ('--yolo=true',), ('--approval', 'yolo'), ('--approval= YOLO ',)):
    with Proxy() as p:
        result = p.ask(approval=flags)
        assert result.returncode == 0 and p.ran() == 1, (flags, result.stderr)
        assert not p.classified and not p.reviewed, (flags, p.classified, p.reviewed)

# In prompt mode the same call is denied when nobody can be asked.
with Proxy() as p:
    result = p.ask(approval=('--approval', 'prompt'))
    assert result.returncode == 0 and not p.ran() and not p.classified, result.stderr
    receipt, = p.outputs()
    assert 'denied' in receipt.lower(), receipt

# Configuration can never turn it on.
for config in ('approval: {default_mode: yolo}\n', 'ask: {approval_mode: yolo}\n'):
    with Proxy(extra=config) as p:
        result = p.ask(approval=())
        assert result.returncode != 0 and 'expected prompt or auto' in result.stderr, (config, result.stderr)
        assert not p.main and not p.ran(), config

# The flags are mutually exclusive, and yolo cannot be spelled as "off".
refused = (
    (('--yolo', '--auto'), 'if any flags in the group [approval yolo auto] are set'),
    (('--auto', '--yolo'), 'if any flags in the group [approval yolo auto] are set'),
    (('--approval', 'prompt', '--yolo'), 'if any flags in the group [approval yolo auto] are set'),
    (('--yolo', '--approval=yolo'), 'if any flags in the group [approval yolo auto] are set'),
    (('--yolo=false',), '--yolo=false is not supported; use --approval prompt'),
    (('--approval', 'always'), 'invalid approval mode "always": must be one of prompt, auto, yolo'),
)
for flags, message in refused:
    with Proxy() as p:
        result = p.ask(approval=flags)
        assert result.returncode != 0 and message in result.stderr, (flags, result.stderr)
        assert not p.main and not p.ran(), flags

# Chat runs unattended and says so in the footer.
for flags in (('--yolo',), ('--approval', 'yolo')):
    with Proxy() as p:
        p.chat(approval=flags)
        assert ' · yolo · ' in p.idle, p.idle
        assert p.ran() == 1 and not p.classified and not p.reviewed

# Shift+Tab leaves yolo for prompting, where a refusal still holds.
with Proxy() as p:
    p.chat(approval=('--yolo',), answer='n', before=b'\x1b[Z')
    assert ' · yolo · ' not in p.ready, p.ready
    assert not p.ran() and not p.classified, p.outputs()

print('OK: yolo runs without review only when asked for on the command line')
