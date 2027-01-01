#!/usr/bin/env python3
"""Skill modules remain memoized bytes behind activation, trust and cell scope."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event

from ask_driver import Ask, tool
from cell_fixture import CellTurns, cell_receipt
from chat_driver import Chat


ROOT = '.config/term-llm/skills/'
IMPORT = "try { return (await import('skill:probe')).answer } catch (e) { return String(e) }"
NOT_ADMITTED = 'module not admitted or trust revoked: skill:probe'
DELAYED_IMPORT = 'await sleep(700); ' + IMPORT


def bundle(root=ROOT, files='[js/index.mjs, js/dep.mjs]', deps='[]'):
    return {
        root + 'probe/SKILL.md': f'''---
name: probe
description: Fixture module
code-mode:
  module: js/index.mjs
  files: {files}
  requires:
    tools: {deps}
---
Probe instructions
''',
        root + 'probe/js/index.mjs': "import {n} from './dep.mjs'; await Promise.resolve(); export const answer = n + 1;",
        root + 'probe/js/dep.mjs': 'export const n = 41;\n',
    }


def result(host, index, call):
    return next(row['content'] for row in host.requests[index]['messages']
                if row['role'] == 'tool' and row['tool_call_id'] == call)


def observed(host, index, call):
    receipt = cell_receipt(result(host, index, call))
    assert receipt['status'] == 'completed', receipt
    return receipt['output']


def ask_call(call_id, tool_name, **args):
    return [tool(call_id, tool_name, json.dumps(args))]


class ReloadRounds:
    def __init__(self):
        self.ready = Event()

    def __len__(self):
        return 8

    def __getitem__(self, index):
        assert self.ready.wait(3)
        if index == 0:
            return ask_call('before', 'spawn_script', code=IMPORT)
        if index == 1:
            assert observed(self.run, index, 'before') == NOT_ADMITTED
            return ask_call('activate', 'activate_skill', name='probe')
        if index == 2:
            note = result(self.run, index, 'activate')
            assert "Code mode module admitted: import('skill:probe')" in note, note
            # Activation was a byte snapshot, not a path granted to the VM.
            (self.run.root / ROOT / 'probe/js/dep.mjs').write_text('export const n = 99;')
            return ask_call('snapshot', 'spawn_script', code=IMPORT)
        if index == 3:
            assert observed(self.run, index, 'snapshot') == '42'
            return ask_call('held', 'spawn_script', code=DELAYED_IMPORT, max_wait=0)
        if index == 4:
            return ask_call('reload', 'activate_skill', name='probe')
        if index == 5:
            old = cell_receipt(result(self.run, index, 'held'))
            assert old['status'] == 'running', old
            return ask_call('revoked', 'wait_script', cell_id=old['cell_id'], max_wait=3)
        if index == 6:
            assert observed(self.run, index, 'revoked') == 'module admission revoked: skill:probe'
            return ask_call('fresh', 'spawn_script', code=IMPORT)
        assert observed(self.run, index, 'fresh') == '100'
        return ['Module reload verified.']


def check_snapshots():
    fixtures = bundle()
    # Bigger than a private response frame, so the worker must reassemble it.
    fixtures[ROOT + 'probe/js/dep.mjs'] += '// ' + ('x' * 100000) + '\n'
    rounds = ReloadRounds()
    with Ask(args=('--tools=spawn_script',), files=fixtures, turns=rounds, start=0, gap=0) as ask:
        rounds.run = ask
        rounds.ready.set()
        assert ask.finish(timeout=12) == 0 and 'Module reload verified.' in ask.text, (ask.text, ask.stderr)


def check_denials():
    turns = [ask_call('activate', 'activate_skill', name='probe'),
             ask_call('import', 'spawn_script', code=IMPORT), ['Checked denial.']]
    for fixtures, policy, error in [
        (bundle('.skills/'), 'skills: {include_project_skills: true}\n', 'require skills.allow_project_code_modules or current yolo'),
        (bundle(deps='[write_file]'), '', 'requires unavailable tool write_file'),
        (bundle(deps='[session_read]'), '', 'requires run-scoped tool session_read'),
    ]:
        with Ask(args=('--tools=spawn_script',), files=fixtures, turns=turns, config_suffix=policy,
                 start=0, gap=0) as ask:
            assert ask.finish() == 0, (ask.text, ask.stderr)
            assert error in result(ask, 1, 'activate'), ask.requests
            assert observed(ask, 2, 'import') == NOT_ADMITTED
    oversized = bundle()
    comment = '// ' + ('x' * (512 * 1024)) + '\n'
    oversized[ROOT + 'probe/js/index.mjs'] += '\n' + comment
    oversized[ROOT + 'probe/js/dep.mjs'] += comment
    with Ask(args=('--tools=spawn_script',), files=oversized, turns=turns, start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.text, ask.stderr)
        assert 'total source size exceeds 1048576 bytes' in result(ask, 1, 'activate')
        assert observed(ask, 2, 'import') == NOT_ADMITTED
    with TemporaryDirectory(prefix='skill-module-boundary-') as tmp:
        home = Path(tmp).resolve()
        for name, text in bundle('.skills/').items():
            path = home / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)
        canary = home / 'private.mjs'
        canary.write_text('export const n = "OUTSIDE-SKILL-CANARY";')
        link = home / '.skills/probe/js/dep.mjs'
        link.unlink()
        link.symlink_to(canary)
        with Ask(args=('--tools=spawn_script',), env={'HOME': str(home)}, turns=turns, start=0, gap=0) as ask:
            assert ask.finish() == 0, (ask.text, ask.stderr)
            assert 'snapshot skill probe modules:' in result(ask, 1, 'activate'), ask.requests
            assert observed(ask, 2, 'import') == NOT_ADMITTED
            assert 'OUTSIDE-SKILL-CANARY' not in json.dumps(ask.requests)


def check_project_opt_in():
    turns = [ask_call('activate', 'activate_skill', name='probe'),
             ask_call('import', 'spawn_script', code=IMPORT), ['Checked project permission.']]
    for args, policy in [
        ((), 'skills: {include_project_skills: true, allow_project_code_modules: true}\n'),
        (('--yolo',), 'skills: {include_project_skills: true}\n'),
    ]:
        with Ask(args=('--tools=spawn_script', *args), files=bundle('.skills/'), turns=turns,
                 config_suffix=policy, start=0, gap=0) as ask:
            assert ask.finish() == 0, (ask.text, ask.stderr)
            assert "Code mode module admitted: import('skill:probe')" in result(ask, 1, 'activate')
            assert observed(ask, 2, 'import') == '42'


def check_guest_import_boundary():
    fixtures = bundle()
    fixtures[ROOT + 'second/SKILL.md'] = bundle()[ROOT + 'probe/SKILL.md'].replace('name: probe', 'name: second').replace('[js/index.mjs, js/dep.mjs]', '[js/index.mjs]')
    fixtures[ROOT + 'second/js/index.mjs'] = 'export const answer = "CROSS-SKILL MODULE WAS LOADED";'
    fixtures[ROOT + 'probe/other.mjs'] = 'export const answer = "ESCAPING MODULE WAS LOADED";'
    fixtures[ROOT + 'probe/js/unlisted.mjs'] = 'export const answer = "UNDECLARED MODULE WAS LOADED";'
    fixtures[ROOT + 'probe/js/index.mjs'] = '''
async function denied(path) { try { return (await import(path)).answer; } catch (e) { return String(e); } }
export const answer = await Promise.all([denied('../other.mjs'), denied('./unlisted.mjs'), denied('node:fs'), denied('skill:second')]);
'''
    turns = [ask_call('second', 'activate_skill', name='second'),
             ask_call('activate', 'activate_skill', name='probe'),
             ask_call('import', 'spawn_script', code=IMPORT), ['Checked import boundary.']]
    with Ask(args=('--tools=spawn_script',), files=fixtures, turns=turns, start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.text, ask.stderr)
        assert "Code mode module admitted: import('skill:second')" in result(ask, 1, 'second')
        denied = json.loads(observed(ask, 3, 'import'))
        assert 'parent-directory import not allowed' in denied[0], denied
        assert 'not in admitted snapshot' in denied[1], denied
        assert 'import scheme not allowed' in denied[2], denied
        assert 'cross-skill module dependencies are not supported' == denied[3], denied


def check_module_uses_cell_tools():
    fixtures = bundle(deps='[read_file]')
    fixtures['sample.txt'] = 'cell read capability'
    fixtures[ROOT + 'probe/js/index.mjs'] = """
const result = await tools.read_file({path: 'sample.txt'});
export const answer = !result.isError && result.text.includes('cell read capability');
"""
    code = """
const top = tools.read_file({path: 'sample.txt'});
const mod = await import('skill:probe');
return mod.answer && !(await top).isError;
"""
    turns = [ask_call('run', 'spawn_script', code=code), ['Checked module tools.']]
    # Named preload counts as activation, but imports use exactly the same
    # broker and policy as tools called by the cell body.
    with Ask(args=('--tools=spawn_script,read_file', '--skills=probe'), files=fixtures, turns=turns,
             start=0, gap=0) as ask:
        assert ask.finish() == 0, (ask.text, ask.stderr)
        assert observed(ask, 1, 'run') == 'true'
        rows = cell_receipt(result(ask, 1, 'run'))['calls']
        assert len(rows) == 2 and all(row['name'] == 'read_file' for row in rows), rows


def check_chat_trust_revoked():
    rounds = [
        {'calls': [('activate', 'activate_skill', {'name': 'probe'})]},
        {'calls': [('inside', 'spawn_script', {'code': IMPORT})]},
        ['Current yolo admitted the module.'],
        {'calls': [('outside', 'spawn_script', {'code': IMPORT})]},
        ['Current prompt mode revoked trust.'],
    ]
    policy = 'skills: {include_project_skills: true}\n'
    with Chat(args=('--tools=spawn_script', '--yolo'), files=bundle('.skills/'), turns=rounds,
              config_suffix=policy, start=0, gap=0) as chat:
        chat.send('Activate and use the module.\r')
        chat.expect('Current yolo admitted the module.')
        chat.expect_idle()
        assert observed(chat, 2, 'inside') == '42'
        chat.send('\x1b[Z')  # Shift-Tab returns approval to prompt mode.
        chat.send('Check current module trust.\r')
        chat.expect('Current prompt mode revoked trust.')
        chat.expect_idle()
        assert observed(chat, 4, 'outside') == NOT_ADMITTED
        assert chat.quit() == 0, chat.text


def check_chat_scope():
    rounds = CellTurns([
        {'calls': [('inside', 'spawn_script', {'code': IMPORT}),
                   ('held', 'spawn_script', {'code': DELAYED_IMPORT, 'max_wait': 0})]},
        ['Skill scope active.'],
        {'calls': [('revoked', 'wait_script', {'cell_from': 'held', 'max_wait': 3}),
                   ('outside', 'spawn_script', {'code': IMPORT})]},
        ['Skill scope restored.'],
    ])
    with Chat(args=('--tools=spawn_script',), files=bundle(), turns=rounds, start=0, gap=0) as chat:
        rounds.run = chat
        chat.send('/skills run probe\r')
        chat.expect('Skill scope active.')
        chat.expect_idle()
        assert observed(chat, 1, 'inside') == '42'
        chat.send('Check the previous module.\r')
        chat.expect('Skill scope restored.')
        chat.expect_idle()
        assert observed(chat, 3, 'revoked') == 'module admission revoked: skill:probe'
        assert observed(chat, 3, 'outside') == NOT_ADMITTED
        assert chat.quit() == 0, chat.text


if __name__ == '__main__':
    check_snapshots()
    check_denials()
    check_project_opt_in()
    check_guest_import_boundary()
    check_module_uses_cell_tools()
    check_chat_trust_revoked()
    check_chat_scope()
    print('OK: activated snapshots, trust, dependencies, revoked generations, scope and import boundaries')
