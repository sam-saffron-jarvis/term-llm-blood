"""Use the historical OpenCode fake peer over verified disposable loopback TLS."""

from contextlib import ExitStack, contextmanager
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import opencode_fixture
from test_delegated_catalog_tagfile import fixture_tls


@contextmanager
def scoped_tls(binary):
    """Yield OC's normal fixture API with an HTTPS URL and fixture-only CA."""
    with ExitStack() as stack:
        root = Path(stack.enter_context(TemporaryDirectory(prefix='b8jt-', dir='/tmp')))
        context, cert = fixture_tls(root, dict(HOME=str(root), TMPDIR=str(root), PATH=os.defpath))

        def secure_peer(address, handler):
            assert address == ('127.0.0.1', 0)
            peer = ThreadingHTTPServer(address, handler)
            try:
                peer.socket = context.wrap_socket(peer.socket, server_side=True)
            except BaseException:
                peer.server_close()
                raise
            return peer

        # OC intentionally hides its server. Swap only the test constructor,
        # before its worker starts, and restore it before launching the CLI.
        with patch.object(opencode_fixture, 'ThreadingHTTPServer', secure_peer):
            fixture = stack.enter_context(opencode_fixture.OC(binary))
        fixture.url = fixture.url.replace('http://', 'https://', 1)
        fixture.env['SSL_CERT_FILE'] = str(cert)
        # Use the normal XDG config lookup, not an override, for file references.
        fixture.env.pop('TERM_LLM_CONFIG', None)
        fixture.config.write_text(fixture.config.read_text(encoding='utf-8').replace(
            fixture.url.replace('https://', 'http://', 1), fixture.url), encoding='utf-8')
        fixture.config.chmod(0o600)
        yield fixture
