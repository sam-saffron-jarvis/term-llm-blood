import json
import re
import sys
from html.parser import HTMLParser

from web_fixture import Web


class Shell(HTMLParser):
    def __init__(self):
        super().__init__()
        self.title = []
        self.scripts = []
        self.in_title = False
        self.in_script = False

    def handle_starttag(self, tag, attrs):
        assert ('id', 'a17-title-injected') not in attrs
        if tag == 'title':
            self.in_title = True
        if tag == 'script':
            self.in_script = True

    def handle_endtag(self, tag):
        if tag == 'title':
            self.in_title = False
        if tag == 'script':
            self.in_script = False

    def handle_data(self, data):
        if self.in_title:
            self.title.append(data)
        if self.in_script:
            self.scripts.append(data)

    def ui_global(self, name):
        match = re.search(rf'\bwindow\.{name}\s*=\s*', '\n'.join(self.scripts))
        assert match is not None, name
        value, _ = json.JSONDecoder().raw_decode(match.string, match.end())
        return value


if __name__ == '__main__':
    title = 'İstanbul 雪 ☕ "quoted" \'single\' \\ &amp; </title><script id="a17-title-injected"></script>'
    with Web(sys.argv[1], '--base-path', '/chat', '--title', title) as w:
        status, _, body = w.get('/chat/')
        assert status == 200, status
        shell = Shell()
        shell.feed(body.decode('utf-8'))
        shell.close()
        assert ''.join(shell.title) == title, shell.title
        assert shell.ui_global('TERM_LLM_UI_TITLE') == title
        assert shell.ui_global('TERM_LLM_UI_PREFIX') == '/chat'
        assert shell.ui_global('TERM_LLM_SHELL_AUTHORIZED') is True
