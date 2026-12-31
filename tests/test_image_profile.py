"""File-backed proxy profile: never send a real request or read user settings."""
from image_driver import Image, make_png
import re,base64

with Image() as h:
    # A private absolute token file is resolved only from the canonical
    # config and with TLS. Invalid output preflight stops before discovery.
    config=h.root/'.config/term-llm/config.yaml';config.parent.mkdir(parents=True)
    key=h.root/'token';key.write_text('fake-test-only\n');key.chmod(0o600)
    profile=h.config.read_text().replace('fake-test-only',key.as_uri()).replace('http://127.0.0.1','https://127.0.0.1')
    config.write_text(profile);config.chmod(0o600);h.config=config
    def preflight(ok):
        p=h.run('test', '-o', '/dev/null')
        assert p.returncode==1 and not h.gets and not h.posts and b'fake-test-only' not in p.stderr
        assert (b'image output path' if ok else b'trusted term-llm config') in p.stderr,p.stderr
    preflight(True)
    key.chmod(0o644);preflight(False);key.chmod(0o600)
    config.write_text(profile.replace('https://','http://'));preflight(False)
    config.write_text(profile.replace('  providers:', '  direct: [chatgpt]\n  providers:'));preflight(False)
    config.write_text(profile.replace(key.as_uri(),'$(echo refused)'));preflight(False)
    config.write_text(profile);config.chmod(0o666);preflight(False)

with Image() as h:
    # A multi-chunk preview must reconstruct the original binary, not a prefix.
    import struct,zlib,random
    def chunk(kind,data):
        return struct.pack('>I',len(data))+kind+data+struct.pack('>I',zlib.crc32(kind+data))
    rng=random.Random(19)
    data=b''.join(b'\0'+rng.randbytes(512*3) for _ in range(512))
    h.data=make_png()[:8]+chunk(b'IHDR',struct.pack('>2I5B',512,512,8,2,0,0,0))+chunk(b'IDAT',zlib.compress(data))+make_png()[-12:]
    p=h.run('test','--no-clipboard','--no-spinner',tty=True,env={'TERM':'xterm-kitty'})
    assert p.returncode==0 and len(h.posts)==1,p.stderr
    parts=re.findall(rb'\x1b_G[^;]+;([a-zA-Z0-9+/=]+)\x1b\\',p.stdout)
    assert len(parts)>200 and all(len(part)<=4096 for part in parts)
    assert base64.b64decode(b''.join(parts),validate=True)==h.data
print('OK: trusted config, private file references and large multi-chunk preview')
