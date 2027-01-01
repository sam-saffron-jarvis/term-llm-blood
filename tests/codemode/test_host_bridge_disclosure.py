#!/usr/bin/env python3
"""Exercise genuine session, skill and write_file approvals inside one cell."""
import json
import secrets
import sys

from background_fixture import approve_route
from host_bridge_fixture import HostBridgeFixture, PROFILE, calls, enable_code, receipt, require_binary, send, spawn
from test_installed_tools_sessions import DECOYS, OWN, seed
from test_installed_tools_skills import skill, write


CODE = '''
async function use(name, args) {
  const r = await tools[name](args);
  if (r.isError || r.timedOut) throw Error(name+': '+r.text);
  return r.text;
}
const spec = {name:'demo', path:'references/plain.txt'};
if (!(await tools.read_skill_resource(spec)).isError) throw Error('premature reference');
const instructions = await use('activate_skill',{name:'demo'});
if (!instructions.includes('references/plain.txt')) throw Error('skill');
const note = (await use('read_skill_resource', spec)).trim().split('\\n').pop();
const page = JSON.parse(await use('session_search',{scope:'history',query:'Orchard LANTERN',limit:4}));
if (page.sessions.length !== 1) throw Error('wrong search scope');
const id = page.sessions[0].session_id;
const prior = JSON.parse(await use('session_read',{session_id:id,limit:2}));
const args = {path:'out.txt',content:note + ': ' + prior.session_id};
if (!(await tools.write_file(args)).isError) throw Error('write not denied');
await use('write_file',args);
return {id,note,prior:prior.session_id};
'''


def check(binary):
    nonce = 'evidence-' + secrets.token_hex(10)
    launch = spawn('scoped', CODE, max_wait=18)
    expected = {'path': 'out.txt', 'content': nonce + ': ' + OWN}

    def peer(body, index):
        assert all(decoy not in json.dumps(body) for decoy in DECOYS)
        if index == 0:
            assert nonce not in json.dumps(body)
            return calls(launch)
        assert index == 1
        result = receipt(body, launch)
        assert result['status'] == 'completed', result
        assert json.loads(result['output']) == {'id': OWN, 'prior': OWN, 'note': nonce}
        return 'Disclosures confirmed.'

    with HostBridgeFixture(binary, peer, enabled=('session_search', 'session_read', 'write_file')) as fx:
        seed(fx)
        fx.config.write_text(fx.config.read_text().replace('skills:\n  enabled: false', 'skills:\n  enabled: true'))
        with (fx.bundle / 'agent.yaml').open('a') as config:
            config.write('session_history: true\nskills: "all"\n')
        demo = skill(fx.config.parent / 'skills', 'demo', 'Read [note](references/plain.txt).', 'user-invocable: false\n')
        write(demo / 'references/plain.txt', nonce)
        with fx.launch('--approval=auto') as tty:
            screen = enable_code(tty, fx)
            for name in ('activate_skill', 'read_skill_resource', 'session_search', 'session_read', 'write_file'):
                assert name in screen, screen
            send(tty, 'Exercise exact call-by-call disclosure.')
            approve_route(tty, fx, 'activate_skill', {'name': 'demo'}, 1, contains=('installed skill',))
            approve_route(tty, fx, 'read_skill_resource', {'name': 'demo','path':'references/plain.txt'}, 1,
                          contains=('referenced text file',))
            approve_route(tty, fx, 'session_search', {'scope':'history','query':'Orchard LANTERN','limit':4},
                          1, contains=(PROFILE, str(fx.db)))
            approve_route(tty, fx, 'session_read', {'session_id':OWN, 'limit':2}, 1, contains=(PROFILE, str(fx.db)))
            approve_route(tty, fx, 'write_file', expected, 1, contains=('workspace',), decision=b'n')
            approve_route(tty, fx, 'write_file', expected, 1, contains=('workspace',), decision=b'')
            assert not (fx.cwd / 'out.txt').exists(), 'write happened before affirmative approval'
            tty.send(b'y')
            tty.expect('Disclosures confirmed.', timeout=7)
            assert fx.posts == 2 and not fx.invocations()
            assert (fx.cwd / 'out.txt').read_text() == expected['content']
            send(tty, '/quit')


if __name__ == '__main__':
    check(require_binary(sys.argv))
    print('OK: selected skill resource, scoped session recall, and denied then approved write_file in real QuickJS')
