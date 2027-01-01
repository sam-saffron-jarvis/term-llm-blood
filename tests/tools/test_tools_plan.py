#!/usr/bin/env python3
"""Integrated update_plan opt-in, replacement validation and clearing."""

from ask_driver import Ask, tool


def main():
    replace = '{"plan":[{"step":"Inspect code","status":"in_progress"}]}'
    invalid = '{"plan":[{"step":"A","status":"in_progress"},{"step":"B","status":"in_progress"}]}'
    calls = [tool(id='set', name='update_plan', arguments=replace, index=0),
             tool(id='reject', name='update_plan', arguments=invalid, index=1),
             tool(id='clear', name='update_plan', arguments='{"plan":[]}', index=2)]
    with Ask(args=('--tools', 'update_plan'), turns=[calls, ['Done.']],
             gap=.01, start=.01) as session:
        assert session.finish(timeout=8) == 0, (session.stdout, session.stderr)
        assert len(session.requests) == 2, session.requests
        results = [m['content'] for m in session.requests[-1]['messages'] if m['role'] == 'tool']
        assert results[0] == 'Plan updated', results
        assert 'plan may contain at most one in_progress step' in results[1], results
        assert 'required array field "plan"' in results[1], results
        assert results[2:] == ['Plan cleared'], results
        for preview in (b'update_plan(update plan: 1 step)', b'update_plan(update plan)', b'update_plan(clear plan)'):
            assert preview in session.stdout, session.stdout


if __name__ == '__main__':
    main()
    print('OK: update_plan replaces, rejects invalid steps and clears')
