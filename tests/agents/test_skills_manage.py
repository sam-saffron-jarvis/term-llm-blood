#!/usr/bin/env python3
"""CLI tests for `skills new`, `copy`, `path`, `validate`, `edit`, `add`, `update`, `--local`, and `--source`."""
from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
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


def test_add_and_update_against_fake_server(binary: str):
    v1_md = '---\nname: upstream-name\ndescription: "Remote skill v1"\n---\n\n# Remote\n\nBody version 1.\n'
    v2_md = '---\nname: upstream-name\ndescription: "Remote skill v2"\n---\n\n# Remote\n\nBody version 2.\n'
    state = {'v2': False}

    class FakeGitHub(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_HEAD(self):
            if self.path.startswith('/repos/acme/repo/contents/skills/remote-skill/SKILL.md?ref=master'):
                self.send_response(200)
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self):
            base = f'http://127.0.0.1:{self.server.server_port}'
            # Simulate main->master fallback by returning 404 for ref=main
            if 'ref=main' in self.path:
                self.send_response(404)
                self.end_headers()
                return
            if self.path.startswith('/repos/acme/repo/contents/skills?ref=master'):
                body = json.dumps([
                    {'name': 'remote-skill', 'path': 'skills/remote-skill', 'type': 'dir'},
                ]).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith('/repos/acme/repo/contents/skills/remote-skill?ref=master'):
                body = json.dumps([
                    {'name': 'SKILL.md', 'path': 'skills/remote-skill/SKILL.md', 'type': 'file',
                     'download_url': f'{base}/acme/repo/master/skills/remote-skill/SKILL.md'},
                    {'name': 'references', 'path': 'skills/remote-skill/references', 'type': 'dir'},
                ]).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path.startswith('/repos/acme/repo/contents/skills/remote-skill/references?ref=master'):
                body = json.dumps([
                    {'name': 'notes.md', 'path': 'skills/remote-skill/references/notes.md', 'type': 'file',
                     'download_url': f'{base}/acme/repo/master/skills/remote-skill/references/notes.md'},
                ]).encode()
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == '/acme/repo/master/skills/remote-skill/SKILL.md':
                body = (v2_md if state['v2'] else v1_md).encode()
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            elif self.path == '/acme/repo/master/skills/remote-skill/references/notes.md':
                body = b'reference-notes\n'
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            else:
                self.send_response(404)
                self.end_headers()

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), FakeGitHub)
    port = srv.server_port
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            extra_env = {
                'GITHUB_API_URL': f'http://127.0.0.1:{port}',
                'TERM_LLM_GITHUB_RAW_BASE_URL': f'http://127.0.0.1:{port}',
            }

            # Non-interactive without --all / --no-tui fails
            p_notty = run_cli(binary, root, 'skills', 'add', 'acme/repo', extra=extra_env, ok=False)
            assert 'use --all' in p_notty.stderr, p_notty.stderr

            # Invalid repo ref fails
            p_badref = run_cli(binary, root, 'skills', 'add', 'not-a-repo', extra=extra_env, ok=False)
            assert 'invalid repository:' in p_badref.stderr, p_badref.stderr

            # --no-tui lists discovered skills without installing
            p_list = run_cli(binary, root, 'skills', 'add', 'acme/repo', '--no-tui', extra=extra_env)
            assert 'Found 1 skill(s):' in p_list.stdout and 'remote-skill (2 files)' in p_list.stdout, p_list.stdout
            installed_dir = root / 'cfg' / 'term-llm' / 'skills' / 'remote-skill'
            assert not installed_dir.exists(), '--no-tui without --all must not install'

            # --all installs skill + nested reference + provenance metadata
            p_add = run_cli(binary, root, 'skills', 'add', 'acme/repo', '--all', extra=extra_env)
            assert 'Installing remote-skill... OK' in p_add.stdout, p_add.stdout
            assert (installed_dir / 'SKILL.md').is_file()
            assert (installed_dir / 'references' / 'notes.md').read_text(encoding='utf-8') == 'reference-notes\n'
            md1 = (installed_dir / 'SKILL.md').read_text(encoding='utf-8')
            assert 'name: remote-skill' in md1, md1
            assert '_provenance_source: github' in md1, md1
            assert '_provenance_remote_name: upstream-name' in md1, md1

            # `skills update` when already up to date
            p_up0 = run_cli(binary, root, 'skills', 'update', 'remote-skill', extra=extra_env)
            assert 'up to date' in p_up0.stdout, p_up0.stdout

            # Switch server to v2; `--dry-run` shows diff without modifying SKILL.md
            state['v2'] = True
            p_dry = run_cli(binary, root, 'skills', 'update', 'remote-skill', '--dry-run', extra=extra_env)
            assert '[dry-run] Would update remote-skill' in p_dry.stdout, p_dry.stdout
            assert 'Body version 1.' in (installed_dir / 'SKILL.md').read_text(encoding='utf-8')

            # Declining confirmation ('n') must NOT overwrite SKILL.md
            p_deny = run_cli(binary, root, 'skills', 'update', 'remote-skill', extra=extra_env, stdin_text='n\n')
            assert 'SKIPPED (user declined)' in p_deny.stdout, p_deny.stdout
            assert 'Body version 1.' in (installed_dir / 'SKILL.md').read_text(encoding='utf-8')

            # Aborting confirmation ('q') must NOT overwrite SKILL.md
            p_quit = run_cli(binary, root, 'skills', 'update', 'remote-skill', extra=extra_env, stdin_text='q\n')
            assert 'Aborted.' in p_quit.stdout, p_quit.stdout
            assert 'Body version 1.' in (installed_dir / 'SKILL.md').read_text(encoding='utf-8')

            # `--yes` applies update and preserves local name + provenance metadata
            p_yes = run_cli(binary, root, 'skills', 'update', 'remote-skill', '--yes', extra=extra_env)
            assert 'UPDATED' in p_yes.stdout, p_yes.stdout
            md2 = (installed_dir / 'SKILL.md').read_text(encoding='utf-8')
            assert 'Body version 2.' in md2, md2
            assert 'name: remote-skill' in md2, md2
            assert '_provenance_source: github' in md2, md2
            assert '_provenance_raw_url:' in md2, md2
    finally:
        srv.shutdown()


def test_add_refuses_unsafe_paths_symlinks_partial_downloads_and_symlink_dir(binary: str):
    mode = {'kind': 'traversal', 'abs_target': ''}

    class EvilGitHub(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            pass

        def do_HEAD(self):
            if self.path == '/repos/acme/evil/contents/skills/escape-skill/SKILL.md?ref=main':
                self.send_response(200)
                self.end_headers()
            else:
                self.send_response(404)
                self.end_headers()

        def do_GET(self):
            p = self.path
            base_raw = f'http://127.0.0.1:{self.server.server_port}'
            if p == '/repos/acme/evil/contents/skills?ref=main':
                items = [{'name': 'escape-skill', 'path': 'skills/escape-skill', 'type': 'dir'}]
                body = json.dumps(items).encode('utf-8')
            elif p == '/repos/acme/evil/contents/skills/escape-skill?ref=main':
                k = mode['kind']
                if k == 'traversal':
                    items = [
                        {'name': 'SKILL.md', 'path': 'skills/escape-skill/SKILL.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/SKILL.md'},
                        {'name': 'pwn.txt', 'path': 'skills/escape-skill/../pwn.txt', 'type': 'file',
                         'download_url': f'{base_raw}/raw/pwn.txt'},
                    ]
                elif k == 'absolute':
                    items = [
                        {'name': 'SKILL.md', 'path': 'skills/escape-skill/SKILL.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/SKILL.md'},
                        {'name': 'pwn.txt', 'path': mode['abs_target'], 'type': 'file',
                         'download_url': f'{base_raw}/raw/pwn.txt'},
                    ]
                elif k == 'symlink':
                    items = [
                        {'name': 'SKILL.md', 'path': 'skills/escape-skill/SKILL.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/SKILL.md'},
                        {'name': 'link.txt', 'path': 'skills/escape-skill/link.txt', 'type': 'symlink',
                         'download_url': f'{base_raw}/raw/pwn.txt'},
                    ]
                elif k == 'halfway':
                    items = [
                        {'name': 'SKILL.md', 'path': 'skills/escape-skill/SKILL.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/SKILL-new.md'},
                        {'name': 'broken.md', 'path': 'skills/escape-skill/broken.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/fail500'},
                    ]
                else:
                    items = [
                        {'name': 'SKILL.md', 'path': 'skills/escape-skill/SKILL.md', 'type': 'file',
                         'download_url': f'{base_raw}/raw/SKILL-new.md'},
                    ]
                body = json.dumps(items).encode('utf-8')
            elif p == '/raw/SKILL.md':
                body = b'---\nname: escape-skill\ndescription: test\n---\nbody\n'
            elif p == '/raw/SKILL-new.md':
                body = b'---\nname: escape-skill\ndescription: updated\n---\nNEW BODY\n'
            elif p == '/raw/pwn.txt':
                body = b'escaped\n'
            elif p == '/raw/fail500':
                self.send_response(500)
                self.end_headers()
                return
            else:
                self.send_response(404)
                self.end_headers()
                return
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    srv = http.server.ThreadingHTTPServer(('127.0.0.1', 0), EvilGitHub)
    port = srv.server_port
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            skills_root = root / 'cfg' / 'term-llm' / 'skills'
            extra_env = {
                'GITHUB_API_URL': f'http://127.0.0.1:{port}',
                'TERM_LLM_GITHUB_RAW_BASE_URL': f'http://127.0.0.1:{port}',
            }

            # 1. Path traversal `../pwn.txt` refused
            mode['kind'] = 'traversal'
            p_trav = run_cli(binary, root, 'skills', 'add', 'acme/evil', '--all', extra=extra_env)
            assert 'FAILED:' in p_trav.stdout and 'unsafe path' in p_trav.stdout, (p_trav.stdout, p_trav.stderr)
            assert not (skills_root / 'pwn.txt').exists(), 'path traversal escaped skill dir'
            assert not (skills_root / 'escape-skill').exists(), 'partial skill dir should not be created'

            # 2. Absolute path refused
            abs_pwn = root / 'abs-pwn.txt'
            mode['kind'] = 'absolute'
            mode['abs_target'] = str(abs_pwn)
            p_abs = run_cli(binary, root, 'skills', 'add', 'acme/evil', '--all', extra=extra_env)
            assert 'FAILED:' in p_abs.stdout and 'unsafe path' in p_abs.stdout, (p_abs.stdout, p_abs.stderr)
            assert not abs_pwn.exists(), 'absolute path escaped skill dir'
            assert not (skills_root / 'escape-skill').exists()

            # 3. Symlink entry in repo refused
            mode['kind'] = 'symlink'
            p_sym = run_cli(binary, root, 'skills', 'add', 'acme/evil', '--all', extra=extra_env)
            assert 'FAILED:' in p_sym.stdout and 'unsafe symlink' in p_sym.stdout, (p_sym.stdout, p_sym.stderr)
            assert not (skills_root / 'escape-skill').exists()

            # 4. Failed download halfway preserves existing old skill byte-for-byte
            existing_dir = skills_root / 'escape-skill'
            existing_dir.mkdir(parents=True, exist_ok=True)
            old_md = '---\nname: escape-skill\ndescription: original\n---\nOLD BODY\n'
            (existing_dir / 'SKILL.md').write_text(old_md, encoding='utf-8')
            (existing_dir / 'keep.txt').write_text('keep-me\n', encoding='utf-8')
            mode['kind'] = 'halfway'
            p_half = run_cli(binary, root, 'skills', 'add', 'acme/evil', '--all', extra=extra_env)
            assert 'FAILED:' in p_half.stdout and '500' in p_half.stdout, (p_half.stdout, p_half.stderr)
            assert (existing_dir / 'SKILL.md').read_text(encoding='utf-8') == old_md, 'old SKILL.md was corrupted'
            assert (existing_dir / 'keep.txt').read_text(encoding='utf-8') == 'keep-me\n', 'old file was lost'
            assert not (existing_dir / 'broken.md').exists(), 'partial file leaked into existing skill'
            leftovers = [p.name for p in skills_root.iterdir() if p.name.startswith('.stage-')]
            assert not leftovers, f'staging dir left behind: {leftovers}'

            # 5. `skills copy` refuses symlink inside skill folder pointing outside
            outside_secret = root / 'outside-secret.txt'
            outside_secret.write_text('top-secret\n', encoding='utf-8')
            (existing_dir / 'references').mkdir()
            os.symlink(outside_secret, existing_dir / 'references' / 'leak.txt')
            p_copy = run_cli(binary, root, 'skills', 'copy', 'escape-skill', 'copied-skill', ok=False)
            assert p_copy.returncode != 0
            assert 'symlink' in p_copy.stderr.lower(), p_copy.stderr
            assert not (skills_root / 'copied-skill').exists(), 'copy must not leave destination behind on refusal'

            # 6. Skill folder that is itself a symlink
            # 6a. `skills add` refuses to overwrite symlinked skill directory; target untouched
            real_target = root / 'real-skill-target'
            real_target.mkdir()
            target_md = (
                '---\n'
                'name: escape-skill\n'
                'description: symlinked target\n'
                'metadata:\n'
                '  _provenance_source: github\n'
                f'  _provenance_raw_url: http://127.0.0.1:{port}/raw/SKILL-new.md\n'
                '---\n'
                'SYMLINKED OLD BODY\n'
            )
            (real_target / 'SKILL.md').write_text(target_md, encoding='utf-8')
            import shutil
            shutil.rmtree(existing_dir)
            os.symlink(real_target, existing_dir)
            mode['kind'] = 'clean'
            p_symdir = run_cli(binary, root, 'skills', 'add', 'acme/evil', '--all', extra=extra_env)
            assert 'FAILED:' in p_symdir.stdout and 'symlink' in p_symdir.stdout.lower(), p_symdir.stdout
            assert existing_dir.is_symlink(), 'skill folder symlink must remain a symlink'
            assert (real_target / 'SKILL.md').read_text(encoding='utf-8') == target_md, 'target must be untouched'

            # 6b. `skills update --yes` updates SKILL.md through symlinked folder and keeps symlink intact
            p_symup = run_cli(binary, root, 'skills', 'update', 'escape-skill', '--yes', extra=extra_env)
            assert 'UPDATED' in p_symup.stdout, (p_symup.stdout, p_symup.stderr)
            assert existing_dir.is_symlink(), 'skills update must preserve symlinked skill folder'
            assert 'NEW BODY' in (real_target / 'SKILL.md').read_text(encoding='utf-8')
    finally:
        srv.shutdown()


if __name__ == '__main__':
    binary = str(Path(sys.argv[1]).resolve())
    test_new_copy_path_validate_edit_and_filters(binary)
    test_add_and_update_against_fake_server(binary)
    test_add_refuses_unsafe_paths_symlinks_partial_downloads_and_symlink_dir(binary)
    print('OK: skills new, copy, path, validate, edit, add, update, --local, and --source')
