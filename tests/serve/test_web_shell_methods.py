import sys

from web_fixture import Web


def main():
    with Web(sys.argv[1]) as w:
        for path in ('/ui/manifest.webmanifest', '/ui/v1/models'):
            status, _, _ = w.request('POST', path)
            assert status in (404, 405), f'POST {path}: expected 404 or 405, got {status}'

            status, _, _ = w.get(path)
            assert status == 200, f'GET {path} after POST: expected 200, got {status}'


if __name__ == '__main__':
    main()
