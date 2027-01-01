#!/usr/bin/env python3
"""Rehearse a two-worker edit on the public workspace reader Git tree; use a full Git clone.

Run with python3 -B tests/parity/builders_repository.py /absolute/path/to/term-llm.
The fixture supplies deterministic model replies over loopback. The actual CLI
must launch workers, read, edit, test, and produce independently usable diffs.
No source changes are applied to this checkout.
"""
import argparse
import json
from pathlib import Path
import shutil
import subprocess

from builders_fixture import (BuildersFixture, WORKSPACE, approve_build, calls, has_result,
                        last_user, opt_in, replay, scratch_empty, workspace_bytes)
import test_builders_journey as journey

REV = '76df9f282a39462c7587376c0de730bbcd019cb5'
SRC = 'src/profile.blood'
OLD = 'worker profile permits no approved workspace readers'
CHECKER = '''line = open("src/profile.blood").read().splitlines()[34]
assert "if readers.is_empty()" in line and "worker profile permits" not in line
print(line.split(chr(34))[1])
'''


class Repository(journey.Concurrent):
    def __init__(self):
        super().__init__(True)
        self.variants = ['No read tools are allowed for this worker',
                         'This worker lacks access to the approved read tools']
        for i in (0, 1):
            self.reads[i][2].update(path=SRC, start_line=35, end_line=35)
            self.edits[i][2].update(path=SRC, old_text=OLD, new_text=self.variants[i])

    def reply(self, body, index):
        if last_user(body) in self.prompts:
            return super().reply(body, index)
        if not has_result(body, self.launch):
            return calls(self.launch)
        members = json.loads(replay(body, self.launch))['members']
        assert len(members) == 2
        for i, receipt in enumerate(members):
            edited = self.original[SRC].replace(OLD.encode(), self.variants[i].encode())
            expected = self.original | {SRC: edited}
            patch = journey.check_member(receipt, f'Variant {i} finished.', self.original, expected)
            assert receipt['test']['status'] == 'passed', receipt['test']
            assert receipt['test']['output'] == self.variants[i] + '\n', receipt['test']
            self.patches.append((patch, expected))
        return journey.ANSWER


def run(binary):
    scenario = Repository()
    with BuildersFixture(binary, scenario.reply) as fixture:
        scenario.fixture = fixture
        source = fixture.cwd / WORKSPACE
        source.mkdir()
        data = subprocess.check_output(['git', 'archive', REV], cwd=Path(__file__).resolve().parents[2])
        subprocess.run(['tar', '-xf', '-', '-C', source], input=data, check=True)
        (source / 'test.py').write_text(CHECKER)
        scenario.original = workspace_bytes(source)
        assert scenario.original[SRC].count(OLD.encode()) == 1
        print('Workspace reader Git tree plus checker:', len(scenario.original), 'files')
        with fixture.launch(rows=40, cols=160) as tty:
            opt_in(tty, fixture)
            tty.send((scenario.question + '\r').encode())
            approve_build(tty, fixture, 'swarm_run', scenario.launch[2], 1,
                          tools=journey.READERS | journey.WRITERS | {'shell'})
            tty.expect(journey.ANSWER, timeout=20)
            tty.expect_idle(timeout=6)
            tty.send(b'/quit\r')
        assert len(scenario.patches) == 2 and fixture.peak == 2
        assert workspace_bytes(source) == scenario.original
        scratch_empty(fixture)
        for i, (patch, expected) in enumerate(scenario.patches):
            dest = fixture.root / f'apply-{i}'
            shutil.copytree(source, dest)
            for flags in (['--check'], []):
                subprocess.run(['git', 'apply', *flags, '-'], input=patch.encode(), cwd=dest, check=True)
            assert workspace_bytes(dest) == expected
            print('git apply --check and byte replay OK:', scenario.variants[i])
        print('OK: approved checks ran on distinct edits; source unchanged; private copies reclaimed')


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('binary', type=Path)
    args = cli.parse_args()
    if not __debug__:
        cli.error('enable Python assertions')
    run(args.binary.resolve())
