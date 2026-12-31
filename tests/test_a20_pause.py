import sys

from scheduler_fixture import Scheduler, job


def main(binary):
    with Scheduler(binary) as s:
        created = s.create(dict(job(name='pause-restart'), enabled=True))
        path = '/v2/jobs/' + created['id']
        trigger = path + '/trigger'
        assert s.get(path)['enabled'] is True

        status, body = s.api('POST', path + '/pause')
        assert status == 200, (status, body)
        assert s.get(path)['enabled'] is False
        status, body = s.api('POST', trigger)
        assert 400 <= status < 500, (status, body)

        s.stop()
        s.start()
        assert s.get(path)['enabled'] is False
        status, body = s.api('POST', trigger)
        assert 400 <= status < 500, (status, body)

        status, body = s.api('POST', path + '/resume')
        assert status == 200, (status, body)
        assert s.get(path)['enabled'] is True
        status, run = s.api('POST', trigger)
        assert status == 202, (status, run)
        finished = s.wait(run['id'])
        assert finished['status'] == 'succeeded', finished


if __name__ == '__main__':
    main(sys.argv[1])
