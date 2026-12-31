#!/usr/bin/env python3
"""Serve the web shell and health endpoint via the --platform selector."""
import json
import sys

from web_fixture import Web


with Web(sys.argv[1], '--base-path=/custom', platform=True) as w:
    status, headers, body = w.get('/custom/')
    assert status == 200, (status, body[:200])
    assert headers.get('content-type', '').startswith('text/html'), headers
    assert b'<html' in body.lower(), body[:200]

    status, _, body = w.get('/custom/v1/health')
    assert status == 200, (status, body)
    assert json.loads(body).get('status') == 'ok', body

print('OK: --platform web serves the shell and health under /custom')
