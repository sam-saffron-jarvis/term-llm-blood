"""Run with python3 -B tests/ask/test_spinner_image.py ./term-llm."""
import os, pty, select, subprocess, sys, termios, time
from pathlib import Path
from image_driver import Image

ARGS = ['watercolour', '--no-display', '--no-clipboard', '-o', 'ok.png']
with Image() as h:
    h.delay = .68
    with h.config.open('a') as f: f.write('theme: {spinner: "#123456"}\n')
    r = h.run(*ARGS, tty=True)
    assert r.returncode == 0 and len(h.posts) == 1, r.stderr
    assert r.stderr.count(b'Generating image') >= 3 and b'38;2;18;52;86m' in r.stderr, r.stderr
    assert r.stderr.rfind(b'Generating image') < r.stderr.rfind(b'\x1b[2K') < r.stderr.find(b'Saved to:'), r.stderr
    assert b'ChatGPT image' not in r.stderr
    for args,env in [(['--no-spinner'],{}), ([],{'TERM_LLM_NO_SPINNER':'1'}), ([],{'CI':'1'})]:
        h.delay = .18
        r = h.run(*ARGS, *args, env=env, tty=True)
        assert r.returncode == 0 and b'\x1b' not in r.stderr and b'Generating' not in r.stderr, r.stderr

with Image() as h:
    h.delay = 8
    master, slave = pty.openpty()
    before = termios.tcgetattr(slave)
    env = dict(TERM_LLM_CONFIG=str(h.config), HOME=str(h.root), TERM='xterm-256color', PATH='/usr/bin:/bin')
    p = subprocess.Popen([str(Path(sys.argv[1]).resolve()), 'image', *ARGS], cwd=h.root, env=env,
                         stdin=slave, stdout=slave, stderr=slave)
    try:
        output = b''; deadline = time.monotonic()+3
        while time.monotonic() < deadline and (not h.posts or b'esc to cancel' not in output):
            if select.select([master],[],[],.05)[0]: output += os.read(master,8192)
        assert len(h.posts) == 1 and b'Generating image' in output, output
        os.write(master, b'\x1b')
        assert p.wait(2) == 130
        assert termios.tcgetattr(slave) == before and not (h.root/'ok.png').exists()
        assert len(h.posts) == len(h.gets) == 1
    finally:
        if p.poll() is None: p.kill(); p.wait()
        os.close(slave); os.close(master)
print('OK: idle image animation, suppression, cancellation, terminal restored and no POST replay')
