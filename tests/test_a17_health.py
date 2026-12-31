import json
import sys

from web_fixture import Web


def assert_json_content_type(headers):
    mime_type = headers.get('content-type', '').split(';', 1)[0].strip().lower()
    assert mime_type == 'application/json', headers


def main():
    with Web(sys.argv[1]) as web:
        status, headers, body = web.get('/ui/v1/health')
        assert status == 200, (status, body)
        assert_json_content_type(headers)
        assert json.loads(body)['status'] == 'ok', body

        status, headers, body = web.get('/ui/v1/a17-unknown-endpoint')
        assert status == 404, (status, body)
        assert_json_content_type(headers)


if __name__ == '__main__':
    main()
