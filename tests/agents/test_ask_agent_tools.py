#!/usr/bin/env python3
"""`ask @agent` offers the tools the agent enables, as Go does.

Run with:
    python3 -B tests/agents/test_ask_agent_tools.py /absolute/path/to/term-llm

Every case talks to the loopback provider from an isolated HOME. Expected tool
sets are Go's built-in agent.yaml lists minus tools Blood does not have.
"""

from __future__ import annotations

import json
from pathlib import Path
import re
import tempfile

from ask_driver import Ask, tool

FAMILY = {'spawn_agent', 'wait_agent', 'continue_agent', 'cancel_agent', 'list_agents'}
CODE = {'spawn_script', 'wait_script', 'cancel_script'}
READERS = {'read_file', 'glob', 'grep'}
EDITORS = READERS | {'write_file', 'edit_file'}

BUILTINS = {
    'active-review': READERS | FAMILY,
    'agent-builder': EDITORS | {'ask_user'},
    'artist': READERS | {'image_generate', 'view_image', 'show_media', 'shell', 'ask_user'},
    'changelog': {'read_file', 'grep', 'shell'},
    'codebase': READERS | {'shell', 'view_image', 'show_media'},
    'commit-message': {'shell', 'read_file'},
    'contain': EDITORS | {'shell', 'ask_user'},
    'developer': EDITORS | FAMILY | CODE | {'shell', 'view_image', 'inspect_media', 'show_media',
                                            'image_generate', 'ask_user', 'update_plan'},
    'editor': EDITORS,
    'extension-builder': EDITORS | FAMILY | {'ask_user', 'shell', 'show_media', 'view_image', 'image_generate', 'update_plan'},
    'extension-reviewer': READERS,
    'file-organizer': READERS | {'shell', 'show_media', 'ask_user'},
    'planner': EDITORS | FAMILY | {'shell', 'ask_user', 'initiate_handover'},
    'reviewer': READERS | {'shell'},
    'shell': {'shell', 'read_file'},
    'sysadmin': EDITORS | CODE | {'shell', 'view_image', 'inspect_media', 'show_media', 'ask_user'},
    'video-editor': {'shell', 'read_file', 'write_file', 'glob', 'view_image', 'inspect_media', 'ask_user'},
    'web-researcher': READERS,
    'widget-builder': EDITORS | {'shell', 'view_image', 'show_media', 'image_generate', 'ask_user'},
}

AGENTS = '.config/term-llm/agents'


def offered(request):
    return {entry['function']['name'] for entry in request.get('tools') or []}


def profile(name, manifest, **files):
    base = f'{AGENTS}/{name}'
    out = {f'{base}/agent.yaml': manifest, f'{base}/system.md': f'Synthetic {name}.'}
    out.update({f'{base}/{path.replace("__", "/")}': body for path, body in files.items()})
    return out


def run(args, turns=(('done',),), files=None, **kw):
    # Prompt mode keeps headless cases independent of any Guardian.
    return Ask(['--approval', 'prompt', '--no-search', *args], turns=[list(t) for t in turns], files=files,
               question='Do the synthetic task.', **kw)


def finish(ask, code=0):
    got = ask.finish(20)
    assert got == code, (got, ask.stdout[-400:], ask.stderr[-600:])
    return ask.stderr.decode()


def result(ask, call_id='r1'):
    for message in ask.requests[-1]['messages']:
        if message.get('role') == 'tool' and message.get('tool_call_id') == call_id:
            return message['content']
    raise AssertionError(('no tool result', ask.requests[-1]['messages']))


def call(name, arguments, agent_files, agent='synth', args=(), **kw):
    """One tool round; returns (tool result, fixture root check, stderr)."""
    return run(['-a', agent, *args], turns=[[tool('r1', name, json.dumps(arguments))], ['done']],
               files=agent_files, **kw)


def builtins_on_the_wire():
    for name, selected in BUILTINS.items():
        # Go registerEnabledTools adds manage_workspace to path selections;
        # FilterToolSpecsForApprovalMode hides it for sysadmin's workspace:none.
        expected = selected if name == 'sysadmin' else selected | {'manage_workspace'}
        for selector in ([f'@{name}'], ['-a', name]):
            with run(selector) as ask:
                finish(ask)
                assert offered(ask.requests[0]) == expected, (name, sorted(offered(ask.requests[0]) ^ expected))


def explicit_tools_replace_the_profile():
    for args, expected in [
        (['--tools', 'read_file,grep'], {'read_file', 'grep', 'manage_workspace'}),
        (['--tools', 'shell'], {'shell'}),  # wider than the editor: Go replaces the list
        (['--tools', 'none'], set()),
    ]:
        with run(['-a', 'editor', *args]) as ask:
            finish(ask)
            assert offered(ask.requests[0]) == expected, (args, offered(ask.requests[0]))
    with run(['@developer', '--tools=none']) as ask:
        finish(ask)
        assert offered(ask.requests[0]) == set()


def installed_profile_with_every_key():
    manifest = '''name: synth
description: every key
model: fixture
provider: ollama
tools:
  enabled: [read_file, grep, update_plan, session_search]
shell: {allow: ["git status"], auto_run: true, scripts: {one: "pwd"}}
read: {dirs: []}
spawn: {max_parallel: 2, max_depth: 1, timeout: 60, allowed_agents: [codebase], agent_models: {codebase: fast}}
mcp: [{name: absent-server, command: /bin/false}]
skills: none
search: true
session_history: true
time_grounding: true
max_turns: 5
include: [extra.md, nested/more.md, missing.md]
output_tool: {name: finish, param: text, description: d}
on_complete: "touch on-complete-ran"
agents_md: "true"
workspace: auto
enable_handover: true
handover_mode: file
memory: {insights_expansion: true, insights_max_tokens: 10}
platform_messages: {web_developer_message: web}
gist_id: abc
allowed_models: ["ollama:fixture"]
future_key: {anything: 1}
'''
    files = profile('synth', manifest, **{'extra.md': 'INCLUDED-ONE', 'nested__more.md': 'INCLUDED-TWO'})
    with run(['@synth'], files=files) as ask:
        err = finish(ask)
        request = ask.requests[0]
        assert offered(request) == {'read_file', 'grep', 'manage_workspace', 'update_plan'}, offered(request)
        system = request['messages'][0]['content']
        assert 'Synthetic synth.' in system and 'INCLUDED-ONE' in system and 'INCLUDED-TWO' in system, system
        # Go emits a conversation anchor for an opted-in profile and folds it
        # into the first user message on this OpenAI-compatible route.
        user, = (m['content'] for m in request['messages'] if m['role'] == 'user')
        developer, separator, prompt = user.partition('\n</developer>\n\n')
        assert separator and prompt == 'Do the synthetic task.', user
        assert re.fullmatch(
            r'<developer>\nConversation started at \d{4}-\d{2}-\d{2} \d{2}:\d{2} [^\n]+ '
            r'\(UTC[+-]\d{2}:\d{2}\)\. This timestamp is fixed and does not update during the conversation\.',
            developer,
        ), user
        assert 'time_grounding' not in err, err
        for text in ['session_history', 'output_tool', 'on_complete',
                     'enable_handover', 'memory insights', 'spawn.agent_models', 'future_key',
                     'include file not found: missing.md', 'absent-server']:
            assert text in err, (text, err)
        assert not (ask.root / 'on-complete-ran').exists()
    # The same bundle by directory, and `agents show`, accept it too.
    with run(['-a', f'./{AGENTS}/synth'], files=files) as ask:
        finish(ask)
        assert offered(ask.requests[0]) == {'read_file', 'grep', 'manage_workspace', 'update_plan'}


def disabled_list_and_no_tool_section():
    files = profile('synth', 'tools: {disabled: [shell, write_file, spawn_agent]}\n')
    with run(['@synth'], files=files) as ask:
        finish(ask)
        names = offered(ask.requests[0])
        assert {'read_file', 'edit_file', 'wait_agent', 'manage_workspace'} <= names, names
        assert not names & {'shell', 'write_file', 'spawn_agent', 'inspect_media'}, names
    for manifest in ['description: plain\n', 'tools: {enabled: []}\n', 'tools: {enabled: [session_search]}\n']:
        with run(['@synth'], files=profile('synth', manifest)) as ask:
            finish(ask)
            assert offered(ask.requests[0]) == set(), (manifest, offered(ask.requests[0]))


def refused_before_any_request():
    for manifest, message in [
        ('tools: {enabled: [not_a_tool]}\n', 'unsupported tool'),
        ('shell: {allow: ["git ["]}\n', 'invalid pattern'),
        ('workspace: sideways\n', 'invalid workspace'),
        ('allowed_models: ["ollama:other"]\n', 'allowed_models'),
    ]:
        with run(['@synth'], files=profile('synth', manifest)) as ask:
            err = finish(ask, 1)
            assert message in err and not ask.requests, (manifest, err)


def read_round_trip():
    files = profile('synth', 'tools: {enabled: [read_file]}\n')
    files['data.txt'] = 'SECRET-WEATHER-42\n'
    with call('read_file', {'path': 'data.txt'}, files) as ask:
        finish(ask)
        assert 'SECRET-WEATHER-42' in result(ask), result(ask)
    with call('read_file', {'path': 'latency.csv'}, {'latency.csv': 'BUILTIN-READ\n'}, agent='reviewer') as ask:
        finish(ask)
        assert 'BUILTIN-READ' in result(ask)


def unapproved_actions_never_run():
    files = profile('synth', 'tools: {enabled: [shell, write_file, edit_file]}\n')
    files['keep.txt'] = 'original\n'
    for name, arguments in [
        ('shell', {'command': 'touch marker'}),
        ('write_file', {'path': 'marker', 'content': 'x'}),
        ('edit_file', {'path': 'keep.txt', 'old_text': 'original', 'new_text': 'changed'}),
    ]:
        with call(name, arguments, files) as ask:
            finish(ask)
            assert 'denied' in result(ask).lower(), (name, result(ask))
            assert not (ask.root / 'marker').exists()
            assert (ask.root / 'keep.txt').read_text() == 'original\n'
    # Built-in developer: same gates.
    with call('shell', {'command': 'touch marker'}, {}, agent='developer') as ask:
        finish(ask)
        assert 'denied' in result(ask).lower() and not (ask.root / 'marker').exists()


def declined_prompt_does_not_run():
    files = profile('synth', 'tools: {enabled: [shell]}\nshell: {allow: ["pwd"]}\n')
    with call('shell', {'command': 'touch marker'}, files, tty=True) as ask:
        ask.expect('touch marker', 15)
        ask.send('n')
        finish(ask)
        assert not (ask.root / 'marker').exists(), ask.text


def allow_listed_shell():
    manifest = '''tools: {enabled: [shell]}
shell:
  allow: ["touch *", "echo *"]
  scripts: {exact: "printf scripted > scripted.txt"}
'''
    files = profile('synth', manifest)
    ran = [
        ({'command': 'touch allowed'}, ['allowed']),
        ({'command': 'touch a && echo ok; touch b'}, ['a', 'b']),
        ({'command': 'printf scripted > scripted.txt'}, ['scripted.txt']),
        ({'command': 'touch meta', 'description': 'd', 'timeout_seconds': 5}, ['meta']),
        # Go's ExtractLeadingCd separates an in-workspace cwd from the command.
        ({'command': 'cd . && touch after-cd'}, ['after-cd']),
    ]
    for arguments, made in ran:
        with call('shell', arguments, files) as ask:
            finish(ask)
            assert 'exit_code: 0' in result(ask), (arguments, result(ask))
            for name in made:
                assert (ask.root / name).exists(), (arguments, name)
    for arguments in [
        {'command': 'touch x; rm -f keep'},
        {'command': 'echo x > marker'},
        {'command': 'echo $(touch marker)'},
        {'command': 'echo `touch marker`'},
        {'command': 'touch marker & true'},
        {'command': 'touch marker\nrm keep'},
        {'command': 'echo prefix && cd . && touch marker'},
        {'command': 'printf scripted > other.txt'},
        {'command': 'touch marker', 'env': {'PATH': '/tmp'}},
    ]:
        with call('shell', arguments, {**files, 'keep': 'k'}) as ask:
            finish(ask)
            assert 'denied' in result(ask).lower(), (arguments, result(ask))
            assert not (ask.root / 'marker').exists() and (ask.root / 'keep').exists(), arguments
    # Without an allow list the same command is refused.
    with call('shell', {'command': 'touch allowed'}, profile('synth', 'tools: {enabled: [shell]}\n')) as ask:
        finish(ask)
        assert 'denied' in result(ask).lower() and not (ask.root / 'allowed').exists()
    # --tools replaces tool lists only; the agent's allow list still applies.
    with call('shell', {'command': 'touch allowed'}, files, args=['--tools', 'shell']) as ask:
        finish(ask)
        assert (ask.root / 'allowed').exists(), result(ask)


def preferences_replace_and_append():
    files = profile('synth', 'tools: {enabled: [read_file]}\n')
    suffix = 'agents:\n  preferences:\n    synth:\n      tools_enabled: [shell]\n      shell_allow: ["touch *"]\n'
    with call('shell', {'command': 'touch allowed'}, files, config_suffix=suffix) as ask:
        finish(ask)
        assert offered(ask.requests[0]) == {'shell'} and (ask.root / 'allowed').exists()


def auto_mode_reviews_broad_and_classified_commands():
    files = profile('synth', 'tools: {enabled: [shell]}\nshell: {allow: ["touch *", "sh *"]}\n')
    # The fixture answers the review with text that is no verdict: denied.
    for command, suffix in [('sh -c "touch marker"', ''),
                            ('touch marker', 'guardian:\n  classify_all_shell: true\n')]:
        with Ask(['--approval', 'auto', '-a', 'synth'], files=files, config_suffix=suffix,
                 turns=[[tool('r1', 'shell', json.dumps({'command': command}))], ['nonsense'], ['done']]) as ask:
            ask.finish(20)
            # Call, review, follow-up: the allow list did not skip the review.
            assert len(ask.requests) == 3 and not (ask.root / 'marker').exists(), (command, ask.stderr)
    # A narrow pattern still runs without a review in auto mode.
    with Ask(['--approval', 'auto', '-a', 'synth'], files=files,
             turns=[[tool('r1', 'shell', '{"command":"touch marker"}')], ['done']]) as ask:
        finish(ask)
        assert len(ask.requests) == 2 and (ask.root / 'marker').exists(), ask.stderr


def unavailable_guardian_keeps_agent_asks_working():
    # Default approval mode, and no reviewer can be built.
    suffix = 'guardian:\n  provider: absent\n  model: none\n'
    files = profile('synth', 'tools: {enabled: [shell]}\nshell: {allow: ["touch allowed", "sh *"]}\n')
    for command, ran in [('touch marker', False), ('sh -c "touch marker"', False), ('touch allowed', True)]:
        with Ask(['-a', 'synth'], files=files, config_suffix=suffix,
                 turns=[[tool('r1', 'shell', json.dumps({'command': command}))], ['done']]) as ask:
            err = finish(ask)
            assert 'Guardian unavailable' in err, err
            assert (ask.root / 'allowed').exists() == ran and not (ask.root / 'marker').exists(), (command, result(ask))
    for args in (['-a', 'synth', '--tools', 'shell'], ['-a', 'synth', '--approval', 'auto']):
        with Ask(args, files=files, config_suffix=suffix) as ask:
            assert 'auto approval unavailable' in finish(ask, 1) and not ask.requests


def read_dirs_and_workspace():
    with tempfile.TemporaryDirectory() as tmp:
        outside = Path(tmp).resolve()
        (outside / 'notes.txt').write_text('OUTSIDE-NOTES\n')
        for manifest, ok in [
            ('tools: {enabled: [read_file]}\n', False),
            (f'tools: {{enabled: [read_file]}}\nread: {{dirs: ["{outside}"]}}\n', True),
        ]:
            for args in ([], ['--tools', 'read_file']):
                arguments = {'path': str(outside / 'notes.txt')}
                with call('read_file', arguments, profile('synth', manifest), args=args) as ask:
                    finish(ask)
                    assert ('OUTSIDE-NOTES' in result(ask)) == ok, (manifest, args, result(ask))
        # A read directory grants no writes, even once approved.
        manifest = f'tools: {{enabled: [write_file]}}\nread: {{dirs: ["{outside}"]}}\n'
        probe = outside / 'must-not-exist.txt'
        with call('write_file', {'path': str(probe), 'content': 'x'}, profile('synth', manifest), tty=True) as ask:
            ask.expect('must-not-exist', 15)
            ask.send('y')
            finish(ask)
            assert not probe.exists()
    # workspace: none stops the current directory being readable by itself.
    files = profile('synth', 'tools: {enabled: [read_file, grep]}\nworkspace: none\n')
    files['data.txt'] = 'HIDDEN-DATA\n'
    for name, arguments in [('read_file', {'path': 'data.txt'}), ('grep', {'pattern': 'HIDDEN', 'path': '.'})]:
        with call(name, arguments, files) as ask:
            finish(ask)
            assert 'HIDDEN-DATA' not in result(ask), result(ask)
    files = profile('synth', 'tools: {enabled: [read_file]}\nworkspace: none\nread: {dirs: ["."]}\n')
    files['data.txt'] = 'GRANTED-DATA\n'
    with call('read_file', {'path': 'data.txt'}, files) as ask:
        finish(ask)
        assert 'GRANTED-DATA' in result(ask), result(ask)
    with run(['@synth'], files=profile('synth', 'tools: {enabled: [read_file]}\nread: {dirs: [/no/such/dir]}\n')) as ask:
        assert 'read.dirs not available' in finish(ask)


def spawn_allow_list():
    files = profile('synth', 'tools: {enabled: [spawn_agent]}\nspawn: {allowed_agents: [codebase]}\n')
    with call('spawn_agent', {'agent_name': 'developer', 'prompt': 'go'}, files) as ask:
        finish(ask)
        assert 'not in the allowed list' in result(ask) and len(ask.requests) == 2, result(ask)
    # Go admits the allowed child headlessly but does not approve its tools.
    spawn = tool('r1', 'spawn_agent', json.dumps({'agent_name': 'codebase', 'prompt': 'Child task', 'wait': 5}))
    shell = tool('child-shell', 'shell', '{"command":"touch denied-child-marker"}')
    with run(['@synth'], turns=[[spawn], [shell], ['child sealed'], ['parent done']], files=files) as ask:
        finish(ask)
        assert len(ask.requests) == 4, ask.requests
        child_first, child_follow = ask.requests[1:3]
        user, = (m['content'] for m in child_first['messages'] if m['role'] == 'user')
        assert user.endswith('\n</developer>\n\nChild task'), user
        denied, = (m for m in child_follow['messages'] if m['role'] == 'tool')
        assert denied['tool_call_id'] == 'child-shell', denied
        assert denied['content'] == 'Error [PERMISSION_DENIED]: interactive approval unavailable', denied
        assert not (ask.root / 'denied-child-marker').exists()
        receipt = json.loads(result(ask))
        assert (receipt['agent_name'], receipt['status'], receipt['output']) == ('codebase', 'completed', 'child sealed'), receipt


def profile_mcp_servers():
    fixture = Path(__file__).resolve().parents[1] / 'support' / 'mcp_fixture.py'
    files = profile('synth', 'mcp: [{name: demo, command: /bin/false}, {name: absent}]\n')
    with tempfile.TemporaryDirectory() as tmp:
        log = Path(tmp).resolve() / 'mcp.log'
        files['.config/term-llm/mcp.json'] = json.dumps(
            {'servers': {'demo': {'command': '/usr/bin/env', 'args': ['python3', str(fixture), str(log)]}}})
        with run(['@synth'], files=files) as ask:
            err = finish(ask)
            assert offered(ask.requests[0]) == {'demo__add', 'demo__echo', 'demo__fail'}, offered(ask.requests[0])
            assert 'absent' in err and log.exists(), err
        log.unlink()
        # A server restricted by the user's config is neither offered nor started.
        suffix = 'mcp:\n  servers:\n    demo:\n      agents: [someone-else]\n'
        with run(['@synth'], files=files, config_suffix=suffix) as ask:
            err = finish(ask)
            assert offered(ask.requests[0]) == set() and 'demo' in err and not log.exists(), err


def include_cannot_leave_the_bundle():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp).resolve()
        bundle = root / 'bundle'
        bundle.mkdir(mode=0o700)
        (root / 'secret.md').write_text('OUTSIDE-SECRET')
        (bundle / 'link.md').symlink_to(root / 'secret.md')
        (bundle / 'dir').symlink_to(root)
        (bundle / 'inside.md').write_text('INSIDE-TEXT')
        (bundle / 'agent.yaml').write_text(
            f'include: [../secret.md, "{root}/secret.md", link.md, dir/secret.md, inside.md]\n')
        with run(['-a', str(bundle)]) as ask:
            err = finish(ask)
            system = ask.requests[0]['messages'][0]['content']
            assert 'OUTSIDE-SECRET' not in system and 'INSIDE-TEXT' in system, system
            assert err.count('include path') == 4, err


for case in [
    builtins_on_the_wire, explicit_tools_replace_the_profile, installed_profile_with_every_key,
    disabled_list_and_no_tool_section, refused_before_any_request, read_round_trip, unapproved_actions_never_run,
    declined_prompt_does_not_run, allow_listed_shell, preferences_replace_and_append,
    auto_mode_reviews_broad_and_classified_commands, unavailable_guardian_keeps_agent_asks_working,
    read_dirs_and_workspace, spawn_allow_list,
    profile_mcp_servers, include_cannot_leave_the_bundle,
]:
    case()
    print('ok', case.__name__, flush=True)
