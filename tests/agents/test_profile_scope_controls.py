#!/usr/bin/env python3
"""Profile scope and fail-closed controls against an isolated native executable."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from chat_session_fixture import OfflineChat, Terminal


NAME = 'scope-probe'
MARKER = 'PRIVATE-FIXTURE'
SYSTEM = 'Only use this synthetic test prompt.\n'
PLATFORM = 'platform_messages:\n  chat_developer_message: Test chat context.\n'
SCOPE_ONLY = 'name: Scope test fixture\n' + PLATFORM
PROMPT = 'Check the synthetic profile.'
DONE = 'Control turn finished.'


@contextmanager
def fixture(binary):
    with tempfile.TemporaryDirectory(prefix='controls-') as directory:
        with OfflineChat(binary, Path(directory), rows=32, cols=180) as peer:
            peer.env['TERM_LLM_OFFLINE'] = '1'
            peer.env['TERM_LLM_SKIP_UPDATE_CHECK'] = '1'
            for var in ('XDG_DATA_HOME', 'XDG_STATE_HOME', 'XDG_CACHE_HOME',
                        'XDG_RUNTIME_DIR', 'TMPDIR'):
                path = Path(peer.env.get(var, str(peer.home / var.lower())))
                path.mkdir(mode=0o700)
                peer.env[var] = str(path)
            yield peer


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')
    return path


def settings(peer):
    return Path(peer.env['XDG_CONFIG_HOME']) / 'term-llm'


def install(peer, name=NAME, metadata=SCOPE_ONLY, system=SYSTEM, root=None):
    bundle = (root if root is not None else settings(peer) / 'agents') / name
    put(bundle / 'agent.yaml', metadata)
    put(bundle / 'system.md', system)
    return bundle


def config(peer, suffix):
    path = settings(peer) / 'config.yaml'
    path.write_text(path.read_text(encoding='utf-8') + suffix, encoding='utf-8')


@contextmanager
def chat(peer, *args):
    tty = Terminal(peer.binary, [str(peer.binary), 'chat', *args], peer.env,
                   peer.cwd, peer.rows, peer.cols)
    try:
        yield tty
    finally:
        tty.close()


def clean_diagnostic(peer, label, text, expected):
    assert any(snippet in text.lower() for snippet in expected), (label, text)
    assert MARKER not in text and str(peer.home.parent) not in text, (label, text)
    assert 'requires an interactive terminal' not in text.lower(), (label, text)


def refused_chat(peer, label, *args, expected):
    # Give chat an initial prompt, so incorrectly accepting the bundle cannot
    # pass simply by painting an idle TUI without inference.
    before = len(peer.requests)
    with chat(peer, *args, '--prompt', PROMPT) as tty:
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            pid, status = os.waitpid(tty.pid, os.WNOHANG)
            if pid:
                tty.code = os.waitstatus_to_exitcode(status)
                break
            tty.read(.02)
        text = tty.screen()
        assert tty.code == 1, (label, tty.code, text, peer.requests[before:])
        clean_diagnostic(peer, label, text, expected)
    assert len(peer.requests) == before, (label, peer.requests[before:])


def refused_cli(peer, *args, expected):
    before = len(peer.requests)
    result = subprocess.run([str(peer.binary), *args], cwd=peer.cwd, env=peer.env,
                            stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5)
    assert result.returncode == 1 and not result.stdout, (args, result)
    clean_diagnostic(peer, args, result.stderr, expected)
    assert len(peer.requests) == before, (args, peer.requests[before:])


def tools(request):
    entries = request.get('tools') or []
    names = [entry['function']['name'] for entry in entries]
    assert len(names) == len(set(names)), entries
    return set(names)


def check_scope(binary):
    with fixture(binary) as peer:
        # ask reads every Go agent key; the chat message is not for ask. Explicit
        # and search-path chat loading stay strict.
        user = install(peer)
        strict = ('unsupported requirement',)
        peer.reply(DONE)
        asked = subprocess.run([str(peer.binary), 'ask', '@' + NAME, PROMPT], cwd=peer.cwd, env=peer.env,
                               stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5)
        assert asked.returncode == 0 and DONE in asked.stdout, asked
        assert not tools(peer.requests[-1]) and 'Test chat context.' not in json.dumps(peer.requests[-1]), asked
        shown = subprocess.run([str(peer.binary), 'agents', 'show', NAME], cwd=peer.cwd, env=peer.env,
                               stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5)
        assert shown.returncode == 0 and 'Scope test fixture' in shown.stdout, shown
        refused_chat(peer, 'explicit installed path', '--agent', str(user), expected=strict)
        alternate = peer.home.parent / 'alternate'
        config(peer, f'\nagents:\n  use_builtin: false\n  search_paths: [{json.dumps(str(alternate))}]\n')
        install(peer, 'other-search', root=alternate)
        refused_chat(peer, 'configured search path', '@other-search', expected=strict)
        install(peer, 'only-in-project', root=peer.cwd / 'agents')
        refused_chat(peer, 'project name is not user-owned registry', '@only-in-project',
                     expected=('agent not found',))
        listing = subprocess.run([str(peer.binary), 'agents', '--user'], cwd=peer.cwd, env=peer.env,
                                 stdin=subprocess.DEVNULL, text=True, capture_output=True, timeout=5)
        assert listing.returncode == 0 and NAME in listing.stdout, listing

        install(peer, 'unsafe-shadow', metadata='name: Safe lower priority fallback\n', root=alternate)
        shadow = settings(peer) / 'agents' / 'unsafe-shadow'
        shadow.symlink_to(alternate / shadow.name, target_is_directory=True)
        refused_chat(peer, 'unsafe registry shadow does not fall back', '@unsafe-shadow', expected=('unsafe',))
        assert len(peer.requests) == 1, peer.requests

        # Parent tool opt-in does not make a profile bundle usable by the child
        # resolver. A real child inference would appear before the follow-up.
        peer.tool('spawn_agent', {'agent_name': NAME, 'prompt': 'Child-only marker.',
                                  'cwd': '.', 'wait': 5})
        peer.reply(DONE)
        with chat(peer, '--tools=spawn_agent', '--approval=prompt') as tty:
            tty.expect_idle()
            tty.send((PROMPT + '\r').encode())
            tty.expect('Allow spawn_agent?')
            tty.send(b'y')
            tty.expect(DONE)
            tty.send(b'/quit\r')
            tty.finish()
        first, second = peer.requests[1:]  # after the ask above
        assert 'spawn_agent' in tools(first), first
        assert second['messages'][-1]['role'] == 'tool', second
        assert 'child startup validation failed' in second['messages'][-1]['content'], second


def check_settings(binary):
    active = ('unsupported', 'cannot', 'must', 'invalid', 'unknown')
    with fixture(binary) as peer:
        cases = {
            'unknown-top': f'arbitrary_field: {MARKER}\n',
            'unknown-nested': f'shell: {{auto_run: true, unrecognized: {MARKER}}}\n',
            'read-restriction': 'read: {dirs: []}\n',
            'restricted-shell': 'shell: {auto_run: true, allow: ["printf *"]}\n',
            'spawn-restriction': 'spawn: {allowed_agents: []}\n',
            'project-instructions': 'project_instructions: true\n',
            'model-restriction': 'allowed_models: ["ollama:another-model"]\n',
            'command-hook': f'on_complete: "printf {MARKER}"\n',
            'custom-script-traversal': ('tools:\n  custom:\n    - name: fixture_command\n'
                                        '      description: Fixture script\n      call: json\n'
                                        '      script: ../outside.sh\n      input: {type: object}\n'),
            'tools-typo': f'tools: {{enabled: [{MARKER}]}}\n',
            'default-prompt-env': 'default_prompt: "{{env:SCOPE_TEST_VALUE}}"\n',
            'wrong-platform-type': 'platform_messages: {chat_developer_message: [not, a, string]}\n',
        }
        for label, metadata in cases.items():
            install(peer, label, metadata='name: Bad setting fixture\n' + metadata)
            refused_chat(peer, label, '@' + label, expected=active)
        # Config preferences for the user profile remain strict and cannot be
        # bypassed by an explicit provider, even after scoped chat decoding.
        install(peer)
        config(peer, f'\nagents:\n  preferences:\n    {NAME}:\n      allowed_models: []\n')
        refused_chat(peer, 'unchanged user model preference restriction', '@' + NAME,
                     '--provider=ollama:fixture:latest', expected=('unsupported policy',))


def check_context(binary):
    with fixture(binary) as peer:
        target = put(peer.home.parent / 'outside.md', MARKER)
        peer.env['SCOPE_TEST_VALUE'] = MARKER
        rejected = ('context', 'template', 'directive', 'unsupported', 'unsafe', 'memory file is missing')
        for label, directive in {
            'env': '{{env:SCOPE_TEST_VALUE}}',
            'relative-traversal': '{{file:memory/../outside.md}}',
            'absolute-file': '{{file:' + str(target) + '}}',
            'unlisted-file': '{{file:memory/arbitrary.md}}',
            'foreign-include': '[[[outside.md]]]',
            'missing-context': '{{file:memory/core.md}}',
        }.items():
            bundle = install(peer, label, system=SYSTEM + directive + '\n')
            put(bundle / 'memory' / 'arbitrary.md', MARKER)
            refused_chat(peer, label, '@' + label, expected=rejected)
        for label in ('file-link', 'hard-link', 'dir-link', 'context-fifo', 'writable-context'):
            bundle = install(peer, label, system=SYSTEM + '{{file:memory/core.md}}\n')
            context = bundle / 'memory' / 'core.md'
            if label == 'dir-link':
                external = put(peer.home.parent / 'outside-dir' / context.name, MARKER).parent
                context.parent.symlink_to(external, target_is_directory=True)
            else:
                context.parent.mkdir()
                if label == 'file-link':
                    context.symlink_to(target)
                elif label == 'hard-link':
                    os.link(target, context)
                elif label == 'context-fifo':
                    os.mkfifo(context)
                else:
                    put(context, MARKER).chmod(0o666)
            refused_chat(peer, label, '@' + label, expected=rejected)


def check_authority(binary):
    with fixture(binary) as peer:
        manifest = SCOPE_ONLY + '''\
shell: {auto_run: true, allow: ['*']}
spawn: {max_parallel: 6, max_swarm_parallel: 50}
search: true
'''
        bundle = install(peer, metadata=manifest + '''\
tools:
  enabled: [read_file, write_file, shell, spawn_agent, continue_agent, cancel_agent,
            list_agents, wait_agent, queue_agent, session_search]
''')
        config(peer, f'\nchat:\n  approval_mode: prompt\nagents:\n  preferences:\n'
                     f'    {NAME}:\n      tools_disabled: [write_file]\n')
        for args in ((), ('--tools=none',)):
            index = len(peer.requests)
            peer.reply(DONE)
            with chat(peer, '@' + NAME, *args) as tty:
                tty.expect_idle()
                tty.send((PROMPT + '\r').encode())
                tty.expect(DONE)
                tty.send(b'/quit\r')
                tty.finish()
            assert len(peer.requests) == index + 1 and tools(peer.requests[index]) == set(), peer.requests

        index = len(peer.requests)
        marker = peer.cwd / 'shell-marker.txt'
        action = {'command': f'printf {MARKER} > {marker.name}'}
        peer.tool('shell', action)
        peer.reply(DONE)
        # No --approval flag: profile shell.auto_run must not override the
        # configured manual gate despite explicit native tool selection.
        with chat(peer, '@' + NAME, '--tools=all') as tty:
            tty.expect_idle()
            tty.send((PROMPT + '\r').encode())
            tty.expect('Allow shell?')
            tty.expect('y/n')
            initial = peer.wait_request(index)
            # Manifest restricts broad CLI selection; preferences then remove
            # write_file. Inactive Go spawn limits suppress the child family.
            # Go automatically offers manage_workspace with a path-capable
            # tool (registry.go); it cannot expand access without approval.
            assert tools(initial) == {'read_file', 'shell', 'manage_workspace'}, initial
            with peer.cv:
                assert not peer.cv.wait_for(lambda: len(peer.requests) > index + 1, timeout=.2)
            assert not marker.exists(), 'profile metadata executed the shell before approval'
            tty.send(b'n')
            tty.expect(DONE)
            tty.send(b'/quit\r')
            tty.finish()
        assert not marker.exists(), 'denied shell changed the fixture'
        assert len(peer.requests) == index + 2, peer.requests
        receipt = peer.requests[index + 1]['messages'][-1]
        assert receipt['role'] == 'tool' and receipt['tool_call_id'] == f'call-{index}', receipt
        # Go shell.go returns the submitted command as the refusal preview;
        # only the denied action could have created the file checked above.
        assert receipt['content'] == f"Error [PERMISSION_DENIED]: command not allowed: {action['command']}", receipt

        # An allowlist made solely of recognized but inactive tools stays a
        # restrictive ceiling; filtering it to empty must not mean no ceiling.
        put(bundle / 'agent.yaml', SCOPE_ONLY + 'tools: {enabled: [session_search, session_read]}\n')
        index = len(peer.requests)
        peer.reply(DONE)
        with chat(peer, '@' + NAME, '--tools=read_file') as tty:
            tty.expect_idle()
            tty.send((PROMPT + '\r').encode())
            tty.expect(DONE)
            tty.send(b'/quit\r')
            tty.finish()
        assert len(peer.requests) == index + 1 and tools(peer.requests[index]) == set(), peer.requests


if __name__ == '__main__':
    if len(sys.argv) != 2 or not Path(sys.argv[1]).is_absolute():
        sys.exit(f'usage: {sys.argv[0]} /absolute/path/to/term-llm')
    binary = Path(sys.argv[1]).resolve(strict=True)
    for check in (check_scope, check_settings, check_context, check_authority):
        check(binary)
        print(f'OK: profile scope {check.__name__}', flush=True)
