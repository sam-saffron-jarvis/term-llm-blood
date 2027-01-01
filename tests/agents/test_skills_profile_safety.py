#!/usr/bin/env python3
"""Bounded bundle reads, shadow prevention, and user-only profile preloads."""
import json
import os

from chatgpt_driver import GPT


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def manifest(root, name, body, extra=''):
    return put(root / name / 'SKILL.md', f'---\nname: {name}\ndescription: Review metadata\n{extra}---\n{body}\n')


def refused(g, *args, diagnostic):
    traffic = (g.gets, len(g.requests), len(g.headers))
    result = g.run(*args, timeout=6)
    assert result.returncode == 1 and not result.stdout, result
    assert (g.gets, len(g.requests), len(g.headers)) == traffic, result
    assert diagnostic in result.stderr, result
    assert os.fsencode(g.root) not in result.stderr and b'PRIVATE-FIXTURE' not in result.stderr


def check_bundles():
    with GPT() as g:
        base = g.root / '.config/term-llm'
        agents = base / 'agents'
        alternate = g.root / 'secondary'
        g.config.write_text(g.config.read_text() +
                            f'\nagents:\n  use_builtin: false\n  search_paths: [{alternate}]\n')
        for name in ['link', 'hard', 'fifo', 'large', 'unsafe-dir', 'duplicate', 'alias', 'regular', 'shadow']:
            put(alternate / name / 'agent.yaml', f'name: Lower {name}\n')
        canary = put(g.root / 'outside.yaml', 'name: PRIVATE-FIXTURE\n')
        link = agents / 'link/agent.yaml'
        link.parent.mkdir(parents=True)
        link.symlink_to(canary)
        hard = agents / 'hard/agent.yaml'
        hard.parent.mkdir()
        os.link(canary, hard)
        fifo = agents / 'fifo/agent.yaml'
        fifo.parent.mkdir()
        os.mkfifo(fifo)
        put(agents / 'large/agent.yaml', 'name: ' + 'x' * 65536)
        unsafe_dir = put(agents / 'unsafe-dir/agent.yaml', 'name: PRIVATE-FIXTURE\n').parent
        unsafe_dir.chmod(0o777)
        put(agents / 'duplicate/agent.yaml', 'name: reviewer\nname: duplicate\n')
        put(agents / 'alias/agent.yaml', 'name: &n reviewer\ndescription: *n\n')
        put(agents / 'regular', 'PRIVATE-FIXTURE')
        (agents / 'shadow').symlink_to(alternate / 'shadow', target_is_directory=True)
        for name, diagnostic in [('link', b'Unsafe'), ('hard', b'Unsafe'), ('fifo', b'Unsafe'),
                                 ('large', b'limit'), ('unsafe-dir', b'Unsafe'),
                                 ('duplicate', b'YAML'), ('alias', b'YAML'),
                                 ('regular', b'Unsafe'), ('shadow', b'Unsafe')]:
            refused(g, 'ask', '--agent', name, '-f', 'not-read.txt', 'Question', diagnostic=diagnostic)

        put(alternate / 'fallback/agent.yaml', 'name: Configured fallback\n')
        found = g.run('agents', 'show', 'fallback')
        assert found.returncode == 0 and b'Source: search-path' in found.stdout, found
        assert g.gets == 0 and not g.requests
        put(g.root / 'agents/decoy/agent.yaml', 'name: Current project\n')
        refused(g, 'ask', '@decoy', 'Question', diagnostic=b'agent not found')
        explicit = g.run('ask', '--agent', './agents/decoy', 'Question')
        assert explicit.returncode == 0 and len(g.requests) == 1, explicit
        assert canary.read_text() == 'name: PRIVATE-FIXTURE\n'


def check_skill_policy():
    with GPT() as g:
        home = g.root / 'home'
        home.mkdir()
        g.env['HOME'] = str(home)
        base = g.root / '.config/term-llm'
        config = g.config.read_text()
        g.config.write_text(config + '\nskills: {include_project_skills: true, enabled: false}\n')
        profiles = base / 'agents'
        put(profiles / 'operator/agent.yaml', 'name: operator\nskills: project-only\n')
        manifest(g.root / '.skills', 'project-only', 'PROJECT-ONLY-BODY')
        manifest(base / 'skills', '010', 'Leading zero name')
        numbered = g.run('skills', 'show', '010')
        assert numbered.returncode == 0 and b'Skill: 010\n' in numbered.stdout, numbered
        # CLI enable beats the global veto, but an eventual profile preload is
        # never resolved from the current project, even after global opt-in.
        g.turns = ['GLOBAL-OFF', 'CLI-ON', 'PROFILE-USER']
        off = g.run('ask', '@operator', 'Question')
        assert off.returncode == 0 and 'PROJECT-ONLY-BODY' not in json.dumps(g.requests[-1]), off
        explicit = g.run('ask', '--skills', 'project-only', 'Question')
        assert explicit.returncode == 0 and 'PROJECT-ONLY-BODY' in json.dumps(g.requests[-1]), explicit
        g.config.write_text(config + '\nskills: {include_project_skills: true}\n')
        refused(g, 'ask', '@operator', 'Question', diagnostic=b'skill not found')
        manifest(base / 'skills', 'project-only', 'USER-COPY-BODY')
        own = g.run('ask', '@operator', 'Question')
        assert own.returncode == 0 and 'USER-COPY-BODY' in json.dumps(g.requests[-1]), own
        assert 'PROJECT-ONLY-BODY' not in json.dumps(g.requests[-1])
        g.config.write_text(config + '\nagents:\n  preferences:\n    operator:\n      allowed_models: ["ollama:other"]\n')
        refused(g, 'ask', '@operator', '--skills=none', '--provider=chatgpt', 'Question',
                diagnostic=b'allowed_models')


if __name__ == '__main__':
    check_bundles()
    check_skill_policy()
    print('ok: unsafe and malformed profile shadows, explicit bundle reads, and project skill policy')
