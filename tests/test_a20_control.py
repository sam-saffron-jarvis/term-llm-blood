import json
import sys

from scheduler_fixture import Scheduler, job


def main(binary):
    with Scheduler(binary) as s:
        def cli_json(*args):
            result = s.cli(*args, '--json')
            assert result.returncode == 0, (args, result.stdout, result.stderr)
            return json.loads(result.stdout)

        original = job(name='control-original')
        created = cli_json('create', '--data', json.dumps(original))
        job_id = created['id']
        path = '/v2/jobs/' + job_id
        assert created['name'] == original['name'], created
        assert created['enabled'] is True, created
        assert [item['id'] for item in cli_json('list')] == [job_id]
        assert cli_json('get', original['name'])['id'] == job_id

        renamed = 'control-renamed'
        updated = cli_json('update', original['name'], '--data', json.dumps({'name': renamed}))
        assert (updated['id'], updated['name']) == (job_id, renamed), updated
        stored = s.get(path)
        assert stored['name'] == renamed and stored['enabled'] is True, stored
        assert stored['trigger_type'] == original['trigger_type'], stored
        for key, value in original['runner_config'].items():
            assert stored['runner_config'][key] == value, stored
        missing = s.cli('get', original['name'], '--json')
        assert missing.returncode != 0, missing.stdout

        for action, enabled in [('pause', False), ('resume', True)]:
            response = cli_json(action, renamed)
            assert response['id'] == job_id and response['enabled'] is enabled, response
            stored = s.get(path)
            assert stored['name'] == renamed and stored['enabled'] is enabled, stored

        deleted = cli_json('delete', renamed)
        assert deleted['id'] == job_id and deleted['deleted'] is True, deleted
        status, response = s.api('GET', path)
        assert status == 404, (status, response)
        assert not cli_json('list')


if __name__ == '__main__':
    main(sys.argv[1])
