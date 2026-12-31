import json
import sys

from web_fixture import Web


def main():
    with Web(sys.argv[1], '--base-path', '/') as w:
        status, headers, body = w.get('/')
        assert status == 200, (status, body)
        assert headers['content-type'].startswith('text/html'), headers
        assert b'<html' in body.lower(), body[:200]

        for resource, field, expected in (
            ('providers', 'name', 'ollama'),
            ('models', 'id', 'tiny'),
        ):
            status, _, body = w.get(f'/v1/{resource}')
            assert status == 200, (resource, status, body)
            catalog = json.loads(body)
            assert catalog['object'] == 'list', catalog
            assert any(entry[field] == expected for entry in catalog['data']), catalog

            status, _, body = w.get(f'/ui/v1/{resource}')
            assert status == 404, (resource, status, body)


if __name__ == '__main__':
    main()
