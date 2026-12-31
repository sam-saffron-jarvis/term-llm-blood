#!/usr/bin/env python3
"""Check standalone edit's atomic publication against Linux POSIX ACLs."""
import errno
import os
from pathlib import Path
import stat
import struct
import sys

from n03_edit_fixture import EditFixture


ACCESS = 'system.posix_acl_access'
DEFAULT = 'system.posix_acl_default'
TARGET = 'notes.txt'
ARGS = ('edit', 'Capitalize the line', '-f', TARGET)
BEFORE = b'quiet line\n'
AFTER = b'QUIET LINE\n'
REPLY = ('[FILE: notes.txt]\n<<<<<<< SEARCH\nquiet line\n=======\nQUIET LINE\n'
         '>>>>>>> REPLACE\n[/FILE]\n')


def acl(group=0):
    # Mode 0640 reports the ACL mask (4), not owning-group access (0).
    # A plain 0640 replacement would grant the owning group read access.
    named_user = 65534 if os.geteuid() != 65534 else 65533
    undefined = 0xFFFFFFFF
    return struct.pack('<I', 2) + b''.join(struct.pack('<HHI', *entry) for entry in (
        (0x01, 6, undefined), (0x02, 4, named_user), (0x04, group, undefined),
        (0x10, 4, undefined), (0x20, 0, undefined),
    ))


def access(path):
    info = path.stat()
    try:
        value = os.getxattr(path, ACCESS)
    except OSError as exc:
        if exc.errno != errno.ENODATA:
            raise
        value = None
    return (info.st_uid, info.st_gid, stat.S_IMODE(info.st_mode), value)


def version(path):
    info = path.stat()
    return (info.st_ino, info.st_mtime_ns, info.st_ctime_ns, path.read_bytes(), access(path))


def prepare(fx):
    target = fx.root / TARGET
    target.write_bytes(BEFORE)
    target.chmod(0o640)
    return target


def review(cli, fx):
    cli.expect('-quiet line')
    cli.expect('+QUIET LINE')
    cli.expect('Apply? y/n')
    assert len(fx.requests) == 1


def check_acl_target(exe):
    with EditFixture(exe, 'ollama', REPLY) as fx:
        target = prepare(fx)
        os.setxattr(target, ACCESS, acl())
        old = version(target)
        assert old[-1][2:] == (0o640, acl())
        with target.open('rb') as original, fx.pty(*ARGS) as cli:
            review(cli, fx)
            assert version(target) == old
            cli.send(b'y')
            code, output = cli.finish()
            assert original.read() == BEFORE
            assert os.getxattr(original.fileno(), ACCESS) == acl()
        if code == 0:
            assert target.read_bytes() == AFTER and target.stat().st_ino != old[0]
            assert access(target) == old[-1], 'approval changed file access'
        else:
            assert code == 1 and b'could not preserve file owner, group, mode or access ACL' in output, (code, output)
            assert version(target) == old, 'refusal changed the original'
        assert list(fx.root.iterdir()) == [target]
        return 'preserved exactly' if code == 0 else 'refused without changes'


def check_inherited_acl(exe):
    with EditFixture(exe, 'chatgpt', REPLY) as fx:
        target = prepare(fx)
        old = version(target)
        assert old[-1][3] is None
        os.setxattr(fx.root, DEFAULT, acl())
        # Demonstrate that an ordinary mode-0600 temp really would inherit it.
        probe = fx.root / 'probe'
        os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        assert os.getxattr(probe, ACCESS)
        probe.unlink()
        with fx.pty(*ARGS) as cli:
            review(cli, fx)
            cli.send(b'y')
            code, output = cli.finish()
        assert code == 0, (code, output)
        assert target.read_bytes() == AFTER and target.stat().st_ino != old[0]
        assert access(target) == old[-1], 'temp inherited a new ACL onto the target'
        assert list(fx.root.iterdir()) == [target]


def check_late_acl_change(exe):
    with EditFixture(exe, 'ollama', REPLY) as fx:
        target = prepare(fx)
        os.setxattr(target, ACCESS, acl())
        old = version(target)
        with fx.pty(*ARGS) as cli:
            review(cli, fx)
            os.setxattr(target, ACCESS, acl(group=4))
            external = version(target)
            assert external[0] == old[0] and external[-1][:3] == old[-1][:3]
            assert external[-1][3] != old[-1][3]
            cli.send(b'y')
            code, output = cli.finish()
        assert code == 1 and b'file changed; rerun edit' in output, (code, output)
        assert version(target) == external
        assert list(fx.root.iterdir()) == [target]


def main():
    exe = Path(sys.argv[1]).resolve(strict=True)
    result = check_acl_target(exe)
    check_inherited_acl(exe)
    check_late_acl_change(exe)
    print(f'OK: original ACL {result}; inherited ACL removed; late ACL change conflicts')


if __name__ == '__main__':
    main()
