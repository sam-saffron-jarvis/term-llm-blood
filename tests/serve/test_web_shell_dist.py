import gzip
import re
import sys
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from web_fixture import Web


class AssetLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.stylesheets = []
        self.scripts = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'link' and 'stylesheet' in (attrs.get('rel') or '').lower().split():
            if attrs.get('href'):
                self.stylesheets.append(attrs['href'])
        elif tag == 'script' and attrs.get('src'):
            self.scripts.append(attrs['src'])


def fetch(w, path, mime_types):
    status, headers, body = w.get(path, headers={'Accept-Encoding': 'gzip'})
    assert status == 200, (path, status)
    assert headers.get('content-type', '').split(';', 1)[0].strip().lower() in mime_types, (path, headers)
    encoding = headers.get('content-encoding', '').strip().lower()
    if encoding == 'gzip':
        body = gzip.decompress(body)
    else:
        assert encoding in ('', 'identity'), (path, encoding)
    return body.decode('utf-8-sig')


def main(binary):
    base = '/chat'
    with Web(binary, '--base-path', base) as w:
        shell = base + '/'
        links = AssetLinks()
        links.feed(fetch(w, shell, {'text/html'}))
        links.close()
        for urls, types, source_pattern in (
            (links.stylesheets, {'text/css'}, r'\{[^{}]+:[^{}]+\}'),
            (links.scripts, {'text/javascript', 'application/javascript'}, r'\b(?:import|export|function|const|let|var)\b'),
        ):
            assert urls, f'no asset linked for {types}'
            for url in urls:
                path = urlsplit(urljoin(shell, url))
                assert not path.scheme and not path.netloc and path.path.startswith(shell), url
                source = fetch(w, path._replace(fragment='').geturl(), types)
                assert len(source.strip()) >= 1024, (url, len(source))
                assert not source.lstrip().startswith('<'), url
                assert re.search(source_pattern, source), url


if __name__ == '__main__':
    main(sys.argv[1])
