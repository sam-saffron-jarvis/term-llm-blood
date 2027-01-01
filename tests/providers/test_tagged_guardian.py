#!/usr/bin/env python3
"""A tagged foreground binding may neither authenticate Guardian nor bypass it."""

from hashlib import sha256
import json
from pathlib import Path
import secrets
import sys

sys.dont_write_bytecode = True
import test_grok_effort_shared as peer
from test_grok_effort_guardian import Guarded, check


class TaggedGuardian(Guarded):
    def no_secrets(self, data):
        super().no_secrets(data)
        if isinstance(data, bytes):
            data = data.decode(errors='replace')
        assert self.caller not in data and self.tag not in data, 'foreground attribution leaked'

    def drain(self):
        rows = super().drain()
        # The same mounted principal must survive the independent review.
        identity = f'{self.provider_url}{peer.MOUNT}\0{peer.TOKEN}'.encode()
        principal = 'proxy-' + sha256(identity).hexdigest()[:24]
        for method, _, headers, _ in rows:
            if method == 'POST':
                assert headers['x-grok-user-id'] == [principal]
            self.no_secrets(json.dumps({k: v for k, v in headers.items() if k != 'authorization'}))
        return rows


if __name__ == '__main__':
    if not __debug__ or len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    with TaggedGuardian(Path(sys.argv[1])) as fx:
        fx.caller, fx.tag = 'sk-tlp-' + secrets.token_hex(32), 'Guardian.lab_' + secrets.token_hex(6)
        # The historical loopback peer expects TOKEN on every scoped operation.
        # Configure only its expected wire value; the CLI gets two separate fields.
        config = fx.config.read_text(encoding='utf-8')
        assert config.count(peer.TOKEN) == 1
        fx.config.write_text(config.replace(peer.TOKEN, f'{fx.caller}\n  tag: {fx.tag}'), encoding='utf-8')
        peer.TOKEN = f'{fx.caller}.{fx.tag}'
        check(fx)
        reviewer_headers = json.dumps(fx.reviews[0][2])
        assert fx.caller not in reviewer_headers and fx.tag not in reviewer_headers
    print('PASS: independent Guardian denial; tagged Grok principal and paired receipt survive review')
