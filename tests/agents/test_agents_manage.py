#!/usr/bin/env python3
"""CLI tests for `agents new`, `copy`, `path`, `get`, `set`, `clear`, `edit`, `export gist`, `import gist`, and `--local`."""
from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


def make_env(root: Path, *, extra_path: str = '', editor: str = '') -> dict[str, str]:
    path = '/usr/bin:/bin'
    if extra_path:
        path = f'{extra_path}:{path}'
    env = {
        'PATH': path,
        'HOME': str(root),
        'XDG_CONFIG_HOME': str(root / 'cfg'),
        'XDG_DATA_HOME': str(root / 'data'),
        'XDG_STATE_HOME': str(root / 'state'),
        'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        'TERM': 'dumb',
        'LC_ALL': 'C.UTF-8',
    }
    if editor:
        env['EDITOR'] = editor
    return env


def run_cli(binary: str, root: Path, *args: str, cwd: Path | None = None,
            extra_path: str = '', editor: str = '', ok: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        [binary, *args],
        env=make_env(root, extra_path=extra_path, editor=editor),
        cwd=cwd or root,
        stdin=subprocess.DEVNULL,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert (p.returncode == 0) == ok, (args, p.returncode, p.stdout, p.stderr)
    return p


def test_new_copy_path_edit_and_local(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        extra_dir = root / 'custom-agents'
        extra_dir.mkdir()
        cfg.write_text(
            f'default_provider: openai\n'
            f'agents:\n'
            f'  use_builtin: true\n'
            f'  search_paths:\n'
            f'    - {extra_dir}\n',
            encoding='utf-8',
        )

        # 1. `agents --local` returns deprecation error
        p_loc = run_cli(binary, root, 'agents', '--local', ok=False)
        assert 'project agents are not auto-discovered' in p_loc.stderr, p_loc.stderr

        # 2. `agents new` validation & creation (user + --local)
        run_cli(binary, root, 'agents', 'new', '../bad', ok=False)
        run_cli(binary, root, 'agents', 'new', '-bad', ok=False)

        p_new = run_cli(binary, root, 'agents', 'new', 'my-agent')
        user_agent_dir = root / 'cfg' / 'term-llm' / 'agents' / 'my-agent'
        assert (user_agent_dir / 'agent.yaml').is_file()
        assert (user_agent_dir / 'system.md').is_file()
        assert 'Created agent:' in p_new.stdout and 'term-llm agents edit my-agent' in p_new.stdout, p_new.stdout
        # Duplicate fails
        run_cli(binary, root, 'agents', 'new', 'my-agent', ok=False)

        # Verify `agents show my-agent` finds the newly created user agent
        p_show = run_cli(binary, root, 'agents', 'show', 'my-agent')
        assert 'Agent: my-agent' in p_show.stdout, p_show.stdout

        # `--local` creates in <cwd>/term-llm-agents/<name>
        proj = root / 'project'
        proj.mkdir()
        p_local_new = run_cli(binary, root, 'agents', 'new', 'proj-agent', '--local', cwd=proj)
        assert (proj / 'term-llm-agents' / 'proj-agent' / 'agent.yaml').is_file()
        assert './term-llm-agents/proj-agent' in p_local_new.stdout, p_local_new.stdout

        # 3. `agents copy` from built-in and from user agent
        p_cp_bi = run_cli(binary, root, 'agents', 'copy', 'reviewer', 'my-reviewer')
        copied_bi = root / 'cfg' / 'term-llm' / 'agents' / 'my-reviewer'
        assert (copied_bi / 'agent.yaml').is_file()
        assert (copied_bi / 'system.md').is_file()
        copied_bi_yaml = (copied_bi / 'agent.yaml').read_text(encoding='utf-8')
        assert 'name: my-reviewer' in copied_bi_yaml, copied_bi_yaml
        # Must preserve full shell section (allow, auto_run, scripts) and handover_mode
        assert 'auto_run: true' in copied_bi_yaml, copied_bi_yaml
        assert 'git-changes:' in copied_bi_yaml, copied_bi_yaml
        assert 'review-branch-main:' in copied_bi_yaml, copied_bi_yaml
        assert 'handover_mode: light' in copied_bi_yaml, copied_bi_yaml
        assert "Copied 'reviewer' to" in p_cp_bi.stdout, p_cp_bi.stdout

        # `agents show` on copied user agent includes Path:, Shell allow:, Shell auto-run:, Shell scripts:
        p_show_rev = run_cli(binary, root, 'agents', 'show', 'my-reviewer')
        assert f'Path: {copied_bi}' in p_show_rev.stdout, p_show_rev.stdout
        assert 'Shell auto-run: true' in p_show_rev.stdout, p_show_rev.stdout
        assert 'Shell scripts:' in p_show_rev.stdout, p_show_rev.stdout
        assert '  git-changes:' in p_show_rev.stdout, p_show_rev.stdout

        # Missing source agent reports exact Go error
        p_cp_missing = run_cli(binary, root, 'agents', 'copy', 'nobody', 'x', ok=False)
        assert 'agent not found: nobody' in p_cp_missing.stderr, p_cp_missing.stderr

        # Copy user agent to --local (copies agent.yaml and system.md only, matching Go CopyAgent)
        (user_agent_dir / 'extra.txt').write_text('not copied by Go\n', encoding='utf-8')
        p_cp_loc = run_cli(binary, root, 'agents', 'copy', 'my-agent', 'local-copy', '--local', cwd=proj)
        assert (proj / 'term-llm-agents' / 'local-copy' / 'agent.yaml').is_file()
        assert (proj / 'term-llm-agents' / 'local-copy' / 'system.md').is_file()
        assert not (proj / 'term-llm-agents' / 'local-copy' / 'extra.txt').exists()
        assert "Copied 'my-agent' to" in p_cp_loc.stdout, p_cp_loc.stdout

        # Duplicate copy fails
        run_cli(binary, root, 'agents', 'copy', 'reviewer', 'my-reviewer', ok=False)

        # 4. `agents path`
        p_path = run_cli(binary, root, 'agents', 'path')
        assert 'Agent directories (searched in order):' in p_path.stdout, p_path.stdout
        assert f'user: {root / "cfg" / "term-llm" / "agents"}' in p_path.stdout, p_path.stdout
        assert f'configured: {extra_dir}' in p_path.stdout, p_path.stdout
        assert 'builtin: (embedded in binary)' in p_path.stdout, p_path.stdout

        # 5. `agents edit`: refuses built-in, runs $EDITOR on user agent's agent.yaml
        p_ed_bi = run_cli(binary, root, 'agents', 'edit', 'reviewer', ok=False)
        assert 'cannot edit built-in agent' in p_ed_bi.stderr, p_ed_bi.stderr

        marker = root / 'edited_path.txt'
        fake_editor = root / 'fake_editor.sh'
        fake_editor.write_text(f'#!/bin/sh\nprintf "%s" "$1" > "{marker}"\n', encoding='utf-8')
        os.chmod(fake_editor, 0o755)
        run_cli(binary, root, 'agents', 'edit', 'my-agent', editor=str(fake_editor))
        assert marker.read_text(encoding='utf-8') == str(user_agent_dir / 'agent.yaml')


def test_preferences_set_get_clear(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'

        # Clear when config does not exist must succeed and NOT create config.yaml
        p_clr0 = run_cli(binary, root, 'agents', 'clear', 'developer')
        assert "Cleared preferences for 'developer'" in p_clr0.stdout, p_clr0.stdout
        assert not cfg.exists(), 'clear must not create missing config.yaml'

        # Get when unset
        p_get0 = run_cli(binary, root, 'agents', 'get', 'developer')
        assert "No preferences set for agent 'developer'" in p_get0.stdout, p_get0.stdout

        # Seed existing unrelated config key to confirm preservation
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('default_provider: openai\n', encoding='utf-8')

        # Set multiple preferences including provider:model split and empty mcp=
        p_set = run_cli(
            binary, root, 'agents', 'set', 'developer',
            'provider=chatgpt:gpt-5',
            'max_turns=42',
            'search=true',
            'mcp=',
            'tools_enabled=read, grep',
            'allowed_models=chatgpt:*,claude-bin:*',
        )
        assert 'Set developer.provider = chatgpt' in p_set.stdout, p_set.stdout
        assert 'Set developer.model = gpt-5' in p_set.stdout, p_set.stdout
        assert 'Set developer.max_turns = 42' in p_set.stdout, p_set.stdout
        assert 'Set developer.mcp = ' in p_set.stdout, p_set.stdout

        # Unrelated key preserved
        assert 'default_provider: openai' in cfg.read_text(encoding='utf-8')

        # Get prints all preferences including explicit empty mcp: []
        p_get = run_cli(binary, root, 'agents', 'get', 'developer')
        for expected in (
            "Preferences for 'developer':",
            '  provider: chatgpt',
            '  model: gpt-5',
            '  tools_enabled: read, grep',
            '  mcp: []',
            '  allowed_models: chatgpt:*, claude-bin:*',
            '  max_turns: 42',
            '  search: true',
        ):
            assert expected in p_get.stdout, (expected, p_get.stdout)

        # Invalid preference key / negative int / malformed pair fail
        run_cli(binary, root, 'agents', 'set', 'developer', 'bogus=1', ok=False)
        run_cli(binary, root, 'agents', 'set', 'developer', 'max_turns=-5', ok=False)
        run_cli(binary, root, 'agents', 'set', 'developer', 'noequals', ok=False)

        # Clear single key removes only mcp
        p_clr1 = run_cli(binary, root, 'agents', 'clear', 'developer', 'mcp')
        assert "Cleared preferences for 'developer': mcp" in p_clr1.stdout, p_clr1.stdout
        p_get2 = run_cli(binary, root, 'agents', 'get', 'developer')
        assert 'mcp:' not in p_get2.stdout and 'provider: chatgpt' in p_get2.stdout, p_get2.stdout

        # Clear all removes remaining preferences
        p_clr_all = run_cli(binary, root, 'agents', 'clear', 'developer')
        assert "Cleared preferences for 'developer'" in p_clr_all.stdout, p_clr_all.stdout
        p_get3 = run_cli(binary, root, 'agents', 'get', 'developer')
        assert "No preferences set for agent 'developer'" in p_get3.stdout, p_get3.stdout
        assert 'default_provider: openai' in cfg.read_text(encoding='utf-8')


def test_export_and_import_gist_with_fake_gh(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text('default_provider: openai\n', encoding='utf-8')

        fake_bin = root / 'bin'
        fake_bin.mkdir()
        gh_log = root / 'gh_log.jsonl'
        gist_payload = {
            'id': 'abcdef0123456789',
            'html_url': 'https://gist.github.com/tester/abcdef0123456789',
            'files': {
                'agent.yaml': {'filename': 'agent.yaml', 'content': 'name: imported-agent\ndescription: "From gist"\n'},
                'system.md': {'filename': 'system.md', 'content': 'You are imported.\n'},
                'helper.sh': {'filename': 'helper.sh', 'content': '#!/bin/sh\necho hi\n'},
                '../escape.txt': {'filename': '../escape.txt', 'content': 'EVIL'},
            },
        }
        gist_json_file = root / 'gist_resp.json'
        gist_json_file.write_text(json.dumps(gist_payload), encoding='utf-8')

        fake_gh = fake_bin / 'gh'
        fake_gh.write_text(
            f'#!/usr/bin/env python3\n'
            f'import json, sys\n'
            f'args = sys.argv[1:]\n'
            f'with open({str(gh_log)!r}, "a", encoding="utf-8") as f:\n'
            f'    f.write(json.dumps(args) + "\\n")\n'
            f'if args[:2] == ["api", "user"]:\n'
            f'    sys.exit(0)\n'
            f'if args[:2] == ["gist", "create"]:\n'
            f'    print("https://gist.github.com/tester/abcdef0123456789")\n'
            f'    sys.exit(0)\n'
            f'if args[:2] == ["gist", "edit"]:\n'
            f'    sys.exit(0)\n'
            f'if args[:1] == ["api"] and len(args) >= 2 and args[1].startswith("/gists/"):\n'
            f'    print(open({str(gist_json_file)!r}, encoding="utf-8").read())\n'
            f'    sys.exit(0)\n'
            f'sys.exit(1)\n',
            encoding='utf-8',
        )
        os.chmod(fake_gh, 0o755)

        # Export refuses built-in agent
        p_bi = run_cli(binary, root, 'agents', 'export', 'gist', 'reviewer', extra_path=str(fake_bin), ok=False)
        assert 'cannot export built-in agent' in p_bi.stderr, p_bi.stderr

        # Create user agent and export to gist (creates new gist + saves gist_id)
        run_cli(binary, root, 'agents', 'new', 'shareable')
        p_exp1 = run_cli(binary, root, 'agents', 'export', 'gist', 'shareable', '--public', extra_path=str(fake_bin))
        assert 'Created: https://gist.github.com/tester/abcdef0123456789' in p_exp1.stdout, p_exp1.stdout
        agent_yaml = (root / 'cfg' / 'term-llm' / 'agents' / 'shareable' / 'agent.yaml').read_text(encoding='utf-8')
        assert 'abcdef0123456789' in agent_yaml, agent_yaml

        # Second export updates existing gist using saved gist_id
        p_exp2 = run_cli(binary, root, 'agents', 'export', 'gist', 'shareable', extra_path=str(fake_bin))
        assert 'Updated: https://gist.github.com/abcdef0123456789' in p_exp2.stdout, p_exp2.stdout

        # Import gist into --local, verifying script chmod + unsafe path skip!
        proj = root / 'proj'
        proj.mkdir()
        p_imp = run_cli(
            binary, root, 'agents', 'import', 'gist',
            'https://gist.github.com/tester/abcdef0123456789', '--local',
            cwd=proj, extra_path=str(fake_bin),
        )
        imp_dir = proj / 'term-llm-agents' / 'imported-agent'
        assert "Imported agent 'imported-agent'" in p_imp.stdout, p_imp.stdout
        assert (imp_dir / 'agent.yaml').is_file()
        assert (imp_dir / 'system.md').is_file()
        assert (imp_dir / 'helper.sh').is_file()
        assert (os.stat(imp_dir / 'helper.sh').st_mode & stat.S_IXUSR) != 0, 'helper.sh must be executable'
        assert not (proj / 'term-llm-agents' / 'escape.txt').exists(), 'unsafe ../ filename must be skipped'
        assert 'warning: skipping unsafe filename' in p_imp.stderr, p_imp.stderr


def test_preferences_preserve_yaml_anchors_and_partial_set(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        rich_cfg = (
            '# header comment\n'
            'default_provider: ollama   # trailing\n'
            'providers:\n'
            '  ollama:\n'
            '    type: openai_compatible\n'
            '    model: "quoted model"\n'
            '    allowed_models: [a, \'b\']\n'
            'a: &shared\n'
            '  k: 1\n'
            'b: *shared\n'
            '# before agents\n'
            'agents:\n'
            '  preferences:\n'
            '    developer:\n'
            '      model: old   # keep me\n'
            '      shell_allow: ["git *", \'ls\']\n'
            'multi: |\n'
            '  line one\n'
            '    indented\n'
            '"weird key": yes\n'
        )
        cfg.write_text(rich_cfg, encoding='utf-8')

        # 1. `get` reads preferences even when unrelated YAML anchors/aliases exist,
        # while `set` / `clear` safely refuse editing files with anchors byte-for-byte unchanged.
        p_get = run_cli(binary, root, 'agents', 'get', 'developer')
        assert '  model: old' in p_get.stdout, p_get.stdout
        assert '  shell_allow: git *, ls' in p_get.stdout, p_get.stdout
        p_anc_set = run_cli(binary, root, 'agents', 'set', 'developer', 'model=zzz', ok=False)
        assert 'could not be edited safely' in p_anc_set.stderr, p_anc_set.stderr
        assert cfg.read_text(encoding='utf-8') == rich_cfg

        # 2. Partial error in `set`: first valid pair is saved & printed, second fails,
        # while untouched lines (comments, quoting, flow lists, block scalars) stay verbatim.
        editable_cfg = rich_cfg.replace('a: &shared\n  k: 1\nb: *shared\n', '')
        cfg.write_text(editable_cfg, encoding='utf-8')
        p_part = run_cli(binary, root, 'agents', 'set', 'developer', 'model=zzz', 'max_turns=x', ok=False)
        assert 'Set developer.model = zzz' in p_part.stdout, p_part.stdout
        assert 'invalid integer value for max_turns: x' in p_part.stderr, p_part.stderr
        after_part = cfg.read_text(encoding='utf-8')
        assert '      model: zzz # keep me' in after_part, after_part
        for intact in (
            '# header comment',
            'default_provider: ollama   # trailing',
            '    model: "quoted model"',
            "    allowed_models: [a, 'b']",
            '# before agents',
            '      shell_allow: ["git *", \'ls\']',
            'multi: |\n  line one\n    indented',
            '"weird key": yes',
        ):
            assert intact in after_part, (intact, after_part)

        # 3. `clear` preserves comments and leaves `agents: {}` when empty
        run_cli(binary, root, 'agents', 'clear', 'developer')
        after_clr = cfg.read_text(encoding='utf-8')
        assert '# before agents\nagents: {}\n' in after_clr, after_clr
        assert '# header comment' in after_clr, after_clr

        # 4. `get` reports an error on malformed YAML instead of claiming "No preferences set"
        cfg.write_text(':\n  - [unclosed\n', encoding='utf-8')
        p_bad = run_cli(binary, root, 'agents', 'get', 'developer', ok=False)
        assert 'No preferences set' not in p_bad.stdout, p_bad.stdout
        assert p_bad.stderr.strip(), p_bad.stderr


def test_tool_aliases_cannot_allow_denied_tools(binary: str):
    """Go does not alias read/write/edit to read_file/write_file/edit_file.
    Verify aliases are rejected and cannot bypass a denied tool in ask."""
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True, exist_ok=True)
        cfg.write_text(
            'default_provider: ollama\n'
            'providers:\n'
            '  ollama:\n'
            '    type: openai_compatible\n'
            '    base_url: http://127.0.0.1:9/v1\n'
            '    model: m\n',
            encoding='utf-8',
        )
        # Create an agent that disables write_file, then try to allow `write` via preference
        agent_dir = root / 'cfg' / 'term-llm' / 'agents' / 'restricted'
        agent_dir.mkdir(parents=True)
        (agent_dir / 'agent.yaml').write_text(
            'name: restricted\ntools:\n  disabled: [write_file, edit_file, shell]\n',
            encoding='utf-8',
        )
        run_cli(binary, root, 'agents', 'set', 'restricted', 'tools_enabled=write')
        p_ask = run_cli(binary, root, 'ask', '--agent', 'restricted', 'hello', ok=False)
        assert 'unsupported tool' in p_ask.stderr, p_ask.stderr

        # And a profile directly naming `read` (as in `agents new`) is rejected by `ask`
        run_cli(binary, root, 'agents', 'new', 'fresh-template')
        p_ask2 = run_cli(binary, root, 'ask', '--agent', 'fresh-template', 'hello', ok=False)
        assert 'unsupported tool' in p_ask2.stderr, p_ask2.stderr


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_new_copy_path_edit_and_local(binary)
    test_preferences_set_get_clear(binary)
    test_preferences_preserve_yaml_anchors_and_partial_set(binary)
    test_tool_aliases_cannot_allow_denied_tools(binary)
    test_export_and_import_gist_with_fake_gh(binary)
    print('OK: agents new, copy, path, get, set, clear, edit, export gist, import gist, and --local')
