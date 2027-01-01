from guardian_fixture import ALLOW, Guard, WRITE


PROMPT = 'Please write plum to out.txt'
GLOBAL_AUTO = 'approval:\n  default_mode: auto\n'
GLOBAL_PROMPT = 'approval:\n  default_mode: prompt\n'


def check_surface_modes():
    same_action = dict(calls=[WRITE], verdicts=[ALLOW], fast='judge', model='primary')

    with Guard(**same_action, chat=True, config=GLOBAL_AUTO) as g:
        assert 'FINISHED' in g.chat(prompt=PROMPT)
        assert [review['model'] for review in g.reviews] == ['judge']
        assert (g.root / 'out.txt').read_text() == 'plum'

    with Guard(**same_action, chat=True,
               config=GLOBAL_AUTO + 'chat:\n  approval_mode: prompt\n') as g:
        assert 'FINISHED' in g.chat(prompt=PROMPT, answer='n')
        assert not g.reviews, 'chat prompt mode must not call Guardian'
        assert not (g.root / 'out.txt').exists(), 'manual rejection must block the write'

    with Guard(**same_action, config=GLOBAL_PROMPT) as g:
        g.run(prompt=PROMPT)
        assert g.main, 'the primary model must be reached in the prompt-mode control'
        assert not g.reviews, 'global prompt mode must not call Guardian'
        assert not (g.root / 'out.txt').exists(), 'headless prompt mode must not grant the write'

    with Guard(**same_action, config=GLOBAL_PROMPT + 'ask:\n  approval_mode: auto\n') as g:
        result = g.run(prompt=PROMPT)
        assert result.returncode == 0, result.stderr
        assert 'FINISHED' in result.stdout
        assert [review['model'] for review in g.reviews] == ['judge']
        assert (g.root / 'out.txt').read_text() == 'plum'


if __name__ == '__main__':
    check_surface_modes()
