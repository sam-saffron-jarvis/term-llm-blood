#!/usr/bin/env python3
"""Check Guardian custom policy loading in headless ask."""

from guardian_fixture import Guard


CONFIG = 'guardian:\n  policy_path: operator.md\n'
MARKER = 'A26 operator policy: review only the requested local plum write.'


def test_relative_custom_policy():
    with Guard(config=CONFIG) as g:
        (g.root / 'operator.md').write_text(MARKER + '\n', encoding='utf-8')
        result = g.run()
        assert result.returncode == 0, result
        assert g.reviews, 'expected a Guardian review request'
        assert any(
            msg['role'] == 'system' and MARKER in msg['content']
            for msg in g.reviews[0]['messages']
        ), g.reviews[0]
        assert (g.root / 'out.txt').read_text(encoding='utf-8') == 'plum'


def test_missing_custom_policy():
    with Guard(config=CONFIG) as g:
        result = g.run()
        assert result.returncode != 0, result
        assert not g.main, g.main
        assert not g.reviews, g.reviews
        assert 'policy' in result.stderr.lower(), result
        assert not (g.root / 'out.txt').exists()


if __name__ == '__main__':
    test_relative_custom_policy()
    test_missing_custom_policy()
    print('OK: Guardian loads a relative custom policy and fails closed if it is missing')
