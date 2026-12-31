import json
import sys

from web_fixture import Web


def main():
    with Web(sys.argv[1]) as web:
        status, _, body = web.get('/ui/v1/capabilities')
        assert status == 200, (status, body)
        capabilities = json.loads(body)
        assert isinstance(capabilities, dict), capabilities

        for name in ('projects', 'worktrees', 'shell', 'live', 'voice_handover', 'attention'):
            feature = capabilities[name]
            assert isinstance(feature, dict), (name, feature)
            assert feature.get('enabled') is False, (name, feature)


if __name__ == '__main__':
    main()
