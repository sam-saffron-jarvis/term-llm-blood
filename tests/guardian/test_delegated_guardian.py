"""Guardian and foreground must agree about delegated ChatGPT effort selectors."""
import json
from chatgpt_driver import GPT
from guardian_fixture import ALLOW, DENY, SHELL


def run(g, fast, allowed, decision=ALLOW):
    settings = f'    allowed_models: [{allowed}]\n'
    if fast:
        settings += f'    fast_model: {fast}\n'
    g.config.write_text(g.config.read_text().replace('proxy:\n', settings + 'proxy:\n'))
    call = dict(type='function_call', id='fc_x', call_id='call_x', name=SHELL[0],
                arguments=json.dumps(SHELL[1]), status='completed')
    g.turns = [[dict(type='response.output_item.done', output_index=0, item=call),
                dict(type='response.completed', response=dict(status='completed', output=[call]))],
               decision, 'FINISHED']
    return g.run('--no-session', 'ask', '--no-search', '--tools', 'shell', '--approval', 'auto',
                 'Append x to count.txt once using the shell')


sol = 'gpt-6.2-sol'
luna = 'gpt-6-luna'
for fast, allowed in [(luna+'-low', sol+', '+luna), ('', sol), (luna+'-low', sol+', '+luna+'-low')]:
    for decision in (ALLOW, DENY, 'invalid'):
        with GPT() as g:
            result = run(g, fast, allowed, decision)
            assert result.returncode == 0 and b'FINISHED' in result.stdout, result
            main, review, follow = g.requests
            assert (main['model'], main['reasoning']['effort']) == (sol, 'medium')
            expected = (luna, 'low') if fast else (sol, 'medium')
            assert (review['model'], review['reasoning']['effort']) == expected
            assert not review.get('tools') and '>>> APPROVAL REQUEST START' in str(review)
            receipt, = [v for v in follow['input'] if v['type']=='function_call_output']
            assert ('denied' in receipt['output'].lower()) == (decision != ALLOW)
            if decision == ALLOW:
                assert (g.root/'count.txt').read_bytes() == b'x'
            else:
                assert not (g.root/'count.txt').exists()

for fast, allowed in [(luna+'-low', sol), (luna+'-low', sol+', '+luna+'-high'),
                      (sol+'-max', sol), (luna+'-unknown', sol+', '+luna),
                      ('other-low', sol+', other'), (luna+'-low', sol+', '+luna+', "bad id"')]:
    with GPT() as g:
        result = run(g, fast, allowed)
        assert result.returncode != 0 and not g.requests and not (g.root/'count.txt').exists(), result
print('OK: independent tool-free Guardian review, wire efforts, exact selectors, denials and disallowed models')
