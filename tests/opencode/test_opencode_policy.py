#!/usr/bin/env python3
"""Check OpenCode Go policy before any loopback provider traffic."""

import sys

from opencode_fixture import OC, answer


PROVIDER = 'opencode-go'
WIRE_MODEL = 'deepseek-v4.1-flash-fast'
SELECTED_MODEL = WIRE_MODEL + '-max'


def configure(f, *, enabled, allowed):
    f.config.write_text(
        'providers:\n'
        f'  {PROVIDER}:\n'
        f'    enabled: {str(enabled).lower()}\n'
        f'    allowed_models: [{allowed}]\n'
        'proxy:\n'
        f'  providers: [{PROVIDER}]\n'
        f'  url: "{f.url}"\n'
        f'  token: "{f.token}"\n'
        'sessions:\n'
        '  enabled: false\n',
        encoding='utf-8',
    )


def reject_before_traffic(f, diagnostic, *args):
    result = f.run(*args)
    assert result.returncode != 0 and not result.stdout, result
    assert diagnostic in result.stderr.lower(), result
    assert not f.requests, (args, f.requests)


def main():
    ask = ('ask', '--text', '--no-spinner', '-p',
           f'{PROVIDER}:{SELECTED_MODEL}', 'hello')
    with OC(sys.argv[1]) as f:
        configure(f, enabled=False, allowed=SELECTED_MODEL)
        reject_before_traffic(f, 'disabled', *ask)
        reject_before_traffic(f, 'disabled', 'models', '-p', PROVIDER, '--json')

        # Use an unrelated model for denial; this does not prescribe whether a
        # base allowlist entry also permits any of its suffixed variants.
        configure(f, enabled=True, allowed='deepseek-v4-pro')
        reject_before_traffic(f, 'allowed_models', *ask)

        configure(f, enabled=True, allowed=SELECTED_MODEL)
        f.turns.append(answer('policy admitted'))
        result = f.run(*ask)
        assert result.returncode == 0 and result.stdout.strip() == 'policy admitted', result
        assert [(r['method'], r['path']) for r in f.requests] == [
            ('GET', '/_proxy/client/v2/providers'),
            ('POST', '/fixture/oc/chat/completions'),
        ], f.requests
        assert f.posts[0]['body']['model'] == WIRE_MODEL, f.posts
        assert f.posts[0]['body']['reasoning_effort'] == 'max', f.posts

    print('OK: OpenCode Go policy rejects before I/O and admits the exact suffixed ID')


if __name__ == '__main__':
    main()
