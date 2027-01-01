"""A reusable job must reauthorize its registry, route and limits at dispatch."""
from pathlib import Path
import subprocess
import sys

from named_agent_job_fixture import Fixture, MODEL


def rejected(fx, name, code, posts=0):
    before = len(fx.requests)
    run = fx.wait(fx.trigger(name)['id'])
    assert run['status'] == 'failed' and run['exit_code'] == code, run
    assert run['error'] and not run.get('response')
    assert len(fx.requests) == before + posts
    events = fx.run_events(run['id'])
    assert events[-1]['event_type'] == 'failed'
    assert not any(e['event_type'].startswith('tool_') for e in events)
    return run


def check(binary):
    with Fixture(binary, autostart=False, extra=('web', '--base-path', '/')) as fx:
        # A custom, canonical XDG user registry must not be replaced with a
        # second lookup in HOME when the service environment is stripped.
        registry = fx.root / 'settings'
        (fx.home / '.config').rename(registry)
        fx.config = registry / 'term-llm' / 'config.yaml'
        manifest = fx.config.parent / 'agents' / fx.agent / 'agent.yaml'
        fx.env.update(XDG_CONFIG_HOME=str(registry), TERM_LLM_CONFIG=str(fx.config),
                      UNRELATED_SECRET='not-for-worker')
        result = subprocess.run([binary, '__named-job'], cwd=fx.server_cwd, env=fx.env,
                                capture_output=True, input=b'{}', timeout=3)
        assert result.returncode != 0 and not result.stdout and not fx.requests
        fx.start()
        job = fx.job('dynamic')
        del job['runner_config']['model'], job['runner_config']['provider']
        fx.create(job)
        baseline = fx.config.read_text()
        installed = manifest.read_text()
        for restricted in [
                baseline.replace(f'allowed_models: [{MODEL}]', 'allowed_models: [other]'),
                baseline.replace('    type:', '    enabled: false\n    type:'),
                baseline.replace('    type:', '    headers: {}\n    type:'),
                baseline.replace('    type:', '    url: ' + fx.provider_url + '\n    type:'),
                baseline + 'proxy: {}\n',
                baseline + f'agents:\n  preferences:\n    {fx.agent}:\n      allowed_models: ["ollama:other"]\n',
        ]:
            assert restricted != baseline
            fx.config.write_text(restricted)
            rejected(fx, 'dynamic', 68)
        fx.config.write_text(baseline)
        manifest.write_text(installed + 'allowed_models: ["ollama:other"]\n')
        rejected(fx, 'dynamic', 68)
        manifest.write_text(installed.replace('max_turns: 4', 'max_turns: 1'))
        limited = rejected(fx, 'dynamic', 65, posts=1)
        assert limited['exit_reason'] == 'max_turns_exceeded' and limited['turn_count'] == 1
        manifest.write_text(installed + f'allowed_models: ["ollama:{MODEL}"]\n')
        for i, root in enumerate([fx.home, registry, fx.server_cwd, fx.root]):
            name = f'private-{i}'
            fx.create(fx.job(name, runner_config={'cwd': str(root), 'read_dir': [str(root)]}))
            rejected(fx, name, 69)
        fx.arm('after_read')
        rid = fx.trigger('dynamic')['id']
        fx.wait_held()
        assert fx.api('GET', '/v1/health') == (200, {'status': 'ok'})
        # Inspect only the synthetic fixture's direct scheduler and actor.
        def child(pid):
            entry, = Path(f'/proc/{pid}/task/{pid}/children').read_text().split()
            return entry
        actor = Path('/proc') / child(child(fx.p.pid))
        keys = {line.split(b'=', 1)[0] for line in (actor / 'environ').read_bytes().split(b'\0') if line}
        assert keys == {b'PATH', b'LANG', b'HOME', b'TERM_LLM_CONFIG', b'XDG_CONFIG_HOME'}
        assert (actor / 'cmdline').read_bytes().split(b'\0') == [b'term-llm', b'__named-job', b'']
        assert (actor / 'cwd').resolve() == fx.workspace
        fx.release()
        final = fx.wait(rid)
        assert final['status'] == 'succeeded' and final['response'] == fx.read_answer, final
        assert len(fx.requests) == 3
    print('OK: reauthorization, route denials, turn cap, registry selection and isolated actor')


if __name__ == '__main__':
    check(sys.argv[1])
