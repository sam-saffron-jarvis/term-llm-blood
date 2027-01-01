#!/usr/bin/env python3
"""Check that the source tree keeps the layout described in AGENTS.md.

Reads only this checkout and prints every violation. Takes no arguments.
"""
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / 'src'
TESTS = ROOT / 'tests'
SRC_DIRS = {'cmd', 'internal', 'macos', 'vendor'}
SRC_FILES = {'package.blood', 'package.lock'}
# Helpers, Go comparisons and fixtures rather than an area with test_*.py files.
NOT_AREAS = {'support', 'parity', 'oracle', 'testdata'}
# Example paths in the guides that belong to the reader's project or profile.
EXAMPLES = {'tests/check.py', 'scripts/memory_recall.py', 'scripts/memory_inspect.py'}
# Port-milestone codes such as a09, b8q, n03 and j52 say nothing about behavior.
MILESTONE = re.compile(r'(?:^|_)(?:[abn]\d{1,2}[a-z]?|[jst]52)(?:_|$)')
# Gitignored build artifacts under src/ whose presence varies with local builds.
IGNORED_SRC_DIRS = (SRC / 'internal/serveui/static/dist',)
problems = []


def is_ignored_src(path):
    return any(path == d or d in path.parents for d in IGNORED_SRC_DIRS)


def report(path, text):
    problems.append(f'{path.relative_to(ROOT)}: {text}')


def files(top, *suffixes):
    return sorted(p for p in top.rglob('*') if p.is_file() and p.suffix in suffixes
                  and '__pycache__' not in p.parts and not is_ignored_src(p))


def namespace_of(path):
    name = path.parent.relative_to(SRC).as_posix().removeprefix('internal/')
    name = name.replace('llm/providers/', 'providers/').replace('providers/responsesproviders/', 'providers/')
    return name.replace('/', '.')


def check_source():
    for path in sorted(SRC.iterdir()):
        if path.name.startswith('.'):
            continue
        if path.name not in (SRC_DIRS if path.is_dir() else SRC_FILES):
            report(path, 'move it into src/cmd or the owning src/internal package')
    for path in sorted((SRC / 'internal').iterdir()):
        if path.is_file():
            report(path, 'move it into a package directory')

    own = [p for top in ('cmd', 'internal') for p in files(SRC / top, '.blood', '.c', '.h', '.inc', '.js')]
    for path in own:
        if MILESTONE.search(path.stem):
            report(path, 'name the file after what it does, not a milestone')

        if path.suffix == '.blood':
            declared = re.findall(r'^namespace\s+(\S+)', path.read_text(), re.M)
            if declared != [namespace_of(path)]:
                report(path, f'must declare only `namespace {namespace_of(path)}`')

    included = set()
    for path in own:
        if path.suffix not in ('.c', '.h', '.inc'):
            continue
        for name in re.findall(r'^\s*#\s*include\s+"([^"]+)"', path.read_text(errors='replace'), re.M):
            if (SRC / name).is_file():
                included.add(name)
            elif name.startswith(('internal/', 'cmd/')):
                report(path, f'missing include {name}')

    linked = set(re.findall(r'"((?:cmd|internal)/[^"]+\.c)"', (SRC / 'package.blood').read_text()))
    for name in sorted(linked):
        if not (SRC / name).is_file():
            report(SRC / 'package.blood', f'lists missing C source {name}')
    for path in own:
        name = path.relative_to(SRC).as_posix()
        if path.suffix == '.c' and name not in linked | included:
            report(path, 'neither listed in package.blood nor included')


def check_package_map():
    page = ROOT / 'PACKAGES.md'
    listed = re.findall(r'^\| `((?:cmd|internal)[^`]*)` \|', page.read_text(), re.M)
    actual = {p.parent.relative_to(SRC).as_posix() for top in ('cmd', 'internal')
              for p in (SRC / top).rglob('*')
              if p.is_file() and not p.name.startswith('.') and not is_ignored_src(p)}
    for name in sorted(actual - set(listed)):
        report(page, f'add a row for {name}')
    for name in sorted(set(listed) - actual):
        report(page, f'remove the row for {name}')
    for name in sorted({n for n in listed if listed.count(n) > 1}):
        report(page, f'duplicate row for {name}')


def check_tests():
    for path in sorted(TESTS.iterdir()):
        if path.is_file() and not path.name.startswith('.'):
            report(path, 'move it into a tests/<area> directory')
    seen = {}
    for path in files(TESTS, '.py'):
        if MILESTONE.search(path.stem):
            report(path, 'name the file after what it covers, not a milestone')
        # Test directories share one import path, so module names must be unique.
        if path.stem in seen:
            report(path, f'same module name as {seen[path.stem].relative_to(ROOT)}')
        seen[path.stem] = path
        if path.name.startswith('test_') and path.relative_to(TESTS).parts[0] in NOT_AREAS:
            report(path, 'tests belong in a tests/<area> directory')


def check_docs():
    pages = [*ROOT.glob('*.md'), *(ROOT / 'docs').glob('*.md')]
    for page in sorted(pages):
        text = page.read_text()
        for link in re.findall(r'\]\(([^)#\s]+)', text):
            if '://' not in link and not link.startswith('mailto:') and not (page.parent / link).exists():
                report(page, f'broken link {link}')
        for name in re.findall(r'(?<![\w/.-])((?:src|scripts|tests)/[\w./-]+\.(?:py|sh|blood|c|h|js|inc|lock))\b', text):
            if name not in EXAMPLES and not (ROOT / name).exists():
                report(page, f'missing path {name}')


check_source()
check_package_map()
check_tests()
check_docs()
for problem in problems:
    print(problem)
if problems:
    sys.exit(f'{len(problems)} layout problem(s)')
print('layout ok')
