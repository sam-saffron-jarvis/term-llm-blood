#!/usr/bin/env python3
"""A saved session's direct URL loads the UI shell and mounted assets."""

import sys
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from web_chat_fixture import Chat


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.base = None
        self.scripts = []
        self.styles = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'base' and self.base is None:
            self.base = attrs.get('href')
        elif tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])
        elif tag == 'link' and 'stylesheet' in (attrs.get('rel') or '').lower().split():
            if attrs.get('href'):
                self.styles.append(attrs['href'])


def main(binary):
    with Chat(binary) as c:
        status, headers, body = c.send('Open this saved chat directly')
        assert status == 200 and b'event: response.completed' in body, (status, body)
        assert b'data: [DONE]' in body, body
        number = headers.get('x-session-number', '')
        assert number.isascii() and number.isdecimal() and int(number) > 0, headers

        path = f'/ui/chat/{number}'
        status, headers, body = c.w.get(path)
        assert status == 200 and headers.get('content-type', '').startswith('text/html'), (
            path, status, headers,
        )
        shell = Shell()
        shell.feed(body.decode('utf-8'))
        shell.close()
        assert shell.base is not None and urljoin(path, shell.base) == '/ui/', shell.base

        for links, mime_types in (
            (shell.scripts, {'text/javascript', 'application/javascript'}),
            (shell.styles, {'text/css'}),
        ):
            assert links, mime_types
            for link in links:
                asset = urlsplit(urljoin('/ui/', link))
                assert not asset.scheme and not asset.netloc and asset.path.startswith('/ui/'), link
                status, headers, body = c.w.get(asset._replace(fragment='').geturl())
                mime = headers.get('content-type', '').split(';', 1)[0].strip().lower()
                assert status == 200 and mime in mime_types and body, (link, status, headers)

        path = '/ui/v1/a18-unknown-route'
        status, _, body = c.w.get(path)
        assert status == 404, (path, status, body[:200])


if __name__ == '__main__':
    main(sys.argv[1])
