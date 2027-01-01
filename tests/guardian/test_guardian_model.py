import json

from guardian_fixture import ALLOW, Guard, WRITE


def test_guardian_model_and_request_isolation():
    directive = 'Fixture primary directive: use the requested filename.'
    private_rationale = 'fixture-review-only-rationale'
    verdict = json.loads(ALLOW)
    verdict['rationale'] = private_rationale
    config = 'guardian:\n  provider: ollama\n  model: specialist\n'

    with Guard(calls=[WRITE], verdicts=[json.dumps(verdict)], config=config,
               fast='judge', cli=('--system-message', directive)) as g:
        run = g.run()
        assert run.returncode == 0, (run.stdout, run.stderr)
        assert (g.root / 'out.txt').read_text() == 'plum'

        assert g.reviews, 'The write must go through Guardian'
        for req in g.reviews:
            assert req['model'] == 'specialist', req['model']
            assert not req.get('tools'), 'Guardian must not receive tool definitions'
            assert directive not in json.dumps(req), 'Primary directives leaked into Guardian'

        assert g.main[0]['model'] == 'primary'
        assert g.main[0].get('tools'), 'Primary should receive tool definitions'
        assert directive in json.dumps(g.main[0]['messages'])
        assert any(m['role'] == 'tool' for m in g.main[-1]['messages'])
        assert private_rationale not in json.dumps(g.main), 'Guardian result leaked into primary'


if __name__ == '__main__':
    test_guardian_model_and_request_isolation()
