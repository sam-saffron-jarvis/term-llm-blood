#!/usr/bin/env python3
"""CLI tests for `skills new`, `copy`, `path`, `validate`, `edit`, `--local`, and `--source`."""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
from pathlib import Path


def make_env(root: Path, *, extra: dict[str, str] | None = None) -> dict[str, str]:
    env = {
        'PATH': '/usr/bin:/bin',
        'HOME': str(root),
        'XDG_CONFIG_HOME': str(root / 'cfg'),
        'XDG_DATA_HOME': str(root / 'data'),
        'XDG_STATE_HOME': str(root / 'state'),
        'TERM_LLM_SKIP_UPDATE_CHECK': '1',
        'TERM': 'dumb',
        'LC_ALL': 'C.UTF-8',
    }
    if extra:
        env.update(extra)
    return env


def run_cli(binary: str, root: Path, *args: str, cwd: Path | None = None,
            extra: dict[str, str] | None = None, stdin_text: str = '',
            ok: bool = True) -> subprocess.CompletedProcess:
    p = subprocess.run(
        [binary, *args],
        env=make_env(root, extra=extra),
        cwd=cwd or root,
        input=stdin_text,
        text=True,
        capture_output=True,
        timeout=30,
    )
    assert (p.returncode == 0) == ok, (args, p.returncode, p.stdout, p.stderr)
    return p


def test_new_copy_path_validate_edit_and_filters(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        work = root / 'work'
        work.mkdir()
        cfg = root / 'cfg' / 'term-llm' / 'config.yaml'
        cfg.parent.mkdir(parents=True)
        cfg.write_text(
            'default_provider: ollama\n'
            'providers:\n'
            '  ollama:\n'
            '    type: openai_compatible\n'
            '    base_url: http://127.0.0.1:9/v1\n'
            '    model: m\n'
            'skills:\n'
            '  include_ecosystem_paths: true\n',
            encoding='utf-8',
        )

        # 1. `skills path` before directories exist shows "(not created)"
        p_path0 = run_cli(binary, root, 'skills', 'path', cwd=work)
        assert 'Skill directories (searched in order):' in p_path0.stdout, p_path0.stdout
        assert f'.skills/: {work / ".skills"} (not created)' in p_path0.stdout, p_path0.stdout
        assert f'term-llm: {root / "cfg" / "term-llm" / "skills"} (not created)' in p_path0.stdout, p_path0.stdout

        # 2. `skills new` validation and creation (user + --local)
        p_bad = run_cli(binary, root, 'skills', 'new', 'bad/name', cwd=work, ok=False)
        assert 'invalid skill name: bad/name' in p_bad.stderr, p_bad.stderr

        p_new = run_cli(binary, root, 'skills', 'new', 'my-skill', cwd=work)
        user_dir = root / 'cfg' / 'term-llm' / 'skills' / 'my-skill'
        assert (user_dir / 'SKILL.md').is_file()
        md = (user_dir / 'SKILL.md').read_text(encoding='utf-8')
        assert 'name: my-skill' in md and '# My Skill' in md, md
        assert f'Created skill: {user_dir}' in p_new.stdout, p_new.stdout
        # Duplicate fails
        p_dup = run_cli(binary, root, 'skills', 'new', 'my-skill', cwd=work, ok=False)
        assert 'skill already exists:' in p_dup.stderr, p_dup.stderr

        # Local skill creation
        p_loc_new = run_cli(binary, root, 'skills', 'new', 'proj-skill', '--local', cwd=work)
        local_dir = work / '.skills' / 'proj-skill'
        assert (local_dir / 'SKILL.md').is_file()
        assert f'Created skill: {local_dir}' in p_loc_new.stdout, p_loc_new.stdout

        # `skills path` now omits "(not created)" and `skills path <name>` prints exact path
        p_path1 = run_cli(binary, root, 'skills', 'path', cwd=work)
        assert '(not created)' not in p_path1.stdout, p_path1.stdout
        p_path_one = run_cli(binary, root, 'skills', 'path', 'my-skill', cwd=work)
        assert p_path_one.stdout.strip() == str(user_dir), p_path_one.stdout
        p_path_missing = run_cli(binary, root, 'skills', 'path', 'nobody', cwd=work, ok=False)
        assert 'skill not found: nobody' in p_path_missing.stderr, p_path_missing.stderr

        # 3. `skills copy` updates name in frontmatter and copies references/scripts/assets
        (user_dir / 'references').mkdir()
        (user_dir / 'references' / 'doc.md').write_text('ref-content\n', encoding='utf-8')
        p_cp = run_cli(binary, root, 'skills', 'copy', 'my-skill', 'my-copy', cwd=work)
        copy_dir = root / 'cfg' / 'term-llm' / 'skills' / 'my-copy'
        assert f"Copied 'my-skill' to '{copy_dir}'" in p_cp.stdout, p_cp.stdout
        assert 'name: my-copy' in (copy_dir / 'SKILL.md').read_text(encoding='utf-8')
        assert (copy_dir / 'references' / 'doc.md').read_text(encoding='utf-8') == 'ref-content\n'
        p_cp_missing = run_cli(binary, root, 'skills', 'copy', 'nobody', 'x', cwd=work, ok=False)
        assert 'skill not found: nobody' in p_cp_missing.stderr, p_cp_missing.stderr

        # Copy to --local
        run_cli(binary, root, 'skills', 'copy', 'my-skill', 'local-copy', '--local', cwd=work)
        assert (work / '.skills' / 'local-copy' / 'SKILL.md').is_file()

        # 4. `skills validate`
        run_cli(binary, root, 'skills', 'validate', cwd=work, ok=False)
        p_val_ok = run_cli(binary, root, 'skills', 'validate', str(user_dir), cwd=work)
        assert p_val_ok.stdout.strip() == 'VALID: my-skill', p_val_ok.stdout
        p_val_no = run_cli(binary, root, 'skills', 'validate', str(work), cwd=work, ok=False)
        assert 'no SKILL.md found in' in p_val_no.stderr, p_val_no.stderr

        # Invalid skill directory
        bad_dir = root / 'cfg' / 'term-llm' / 'skills' / 'broken-skill'
        bad_dir.mkdir()
        (bad_dir / 'SKILL.md').write_text('---\nname: Bad--Name\ndescription: x\n---\nbody\n', encoding='utf-8')
        p_val_bad = run_cli(binary, root, 'skills', 'validate', str(bad_dir), cwd=work)
        assert p_val_bad.stdout.startswith('INVALID:'), p_val_bad.stdout

        p_val_all = run_cli(binary, root, 'skills', 'validate', '--all', cwd=work)
        assert 'VALID: my-skill (user)' in p_val_all.stdout, p_val_all.stdout
        assert 'VALID: proj-skill (local)' in p_val_all.stdout, p_val_all.stdout
        assert 'INVALID:' in p_val_all.stdout and '1 invalid' in p_val_all.stdout, p_val_all.stdout

        # 5. `skills edit` invokes $EDITOR on SKILL.md
        marker = root / 'edited.txt'
        fake_ed = root / 'ed.sh'
        fake_ed.write_text(f'#!/bin/sh\nprintf "%s" "$1" > "{marker}"\n', encoding='utf-8')
        os.chmod(fake_ed, 0o755)
        run_cli(binary, root, 'skills', 'edit', 'my-skill', cwd=work, extra={'EDITOR': str(fake_ed)})
        assert marker.read_text(encoding='utf-8') == str(user_dir / 'SKILL.md')
        run_cli(binary, root, 'skills', 'edit', 'nobody', cwd=work, extra={'EDITOR': str(fake_ed)}, ok=False)

        # 6. `skills --local` and `skills --source <src>`
        p_list_loc = run_cli(binary, root, 'skills', '--local', cwd=work)
        assert 'proj-skill' in p_list_loc.stdout and 'my-skill' not in p_list_loc.stdout, p_list_loc.stdout

        claude_skill = root / '.claude' / 'skills' / 'claude-demo'
        claude_skill.mkdir(parents=True)
        (claude_skill / 'SKILL.md').write_text('---\nname: claude-demo\ndescription: Claude demo\n---\nhi\n', encoding='utf-8')
        p_src_cl = run_cli(binary, root, 'skills', '--source', 'claude', cwd=work)
        assert '[claude] ~/.claude/skills/' in p_src_cl.stdout and 'claude-demo' in p_src_cl.stdout, p_src_cl.stdout
        assert 'my-skill' not in p_src_cl.stdout, p_src_cl.stdout

        p_src_bad = run_cli(binary, root, 'skills', '--source', 'bogus', cwd=work, ok=False)
        assert 'unknown source: bogus' in p_src_bad.stderr, p_src_bad.stderr


def test_broken_nearest_skill_is_not_replaced_by_shadowed_one(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        (root / '.git').mkdir()
        skills_root = root / 'cfg' / 'term-llm' / 'skills'
        (skills_root / 'dup').mkdir(parents=True)
        (skills_root / 'dup' / 'SKILL.md').write_text('---\nname: dup\ndescription: user\n---\nuser body\n')
        near = root / '.skills' / 'dup'
        near.mkdir(parents=True)
        for broken in ('---\nname: dup\n---\nno description\n',
                       '---\nname: dup\ndescription: x\nmetadata: text\n---\nbad metadata\n'):
            (near / 'SKILL.md').write_text(broken)
            run_cli(binary, root, 'skills', 'path', 'dup', ok=False)
            run_cli(binary, root, 'skills', 'copy', 'dup', 'copied', ok=False)
            assert not (skills_root / 'copied').exists(), 'copied the shadowed skill instead'
        # A name outside ASCII gets a heading, not a crash.
        run_cli(binary, root, 'skills', 'new', 'n\u00efce')
        assert '# N\u00efce' in (skills_root / 'n\u00efce' / 'SKILL.md').read_text(encoding='utf-8')


def test_copy_refuses_link_outside_skill(binary: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        skills_root = root / 'cfg' / 'term-llm' / 'skills'
        source = skills_root / 'linked'
        (source / 'references').mkdir(parents=True)
        (source / 'SKILL.md').write_text('---\nname: linked\ndescription: d\n---\nbody\n', encoding='utf-8')
        secret = root / 'outside-secret.txt'
        secret.write_text('top-secret\n', encoding='utf-8')
        os.symlink(secret, source / 'references' / 'leak.txt')
        p = run_cli(binary, root, 'skills', 'copy', 'linked', 'copied', ok=False)
        assert 'symlink' in p.stderr.lower(), p.stderr
        assert [x.name for x in skills_root.iterdir()] == ['linked'], list(skills_root.iterdir())


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_new_copy_path_validate_edit_and_filters(binary)
    test_broken_nearest_skill_is_not_replaced_by_shadowed_one(binary)
    test_copy_refuses_link_outside_skill(binary)
    print('OK: skills new, copy, path, validate, edit, --local, and --source')
