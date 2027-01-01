import sys

from stores_fixture import Lab


KINDS = ('jobs', 'proxy', 'sessions')


def main():
    for actual in KINDS:
        with Lab(sys.argv[1]) as lab:
            lab.init(actual)
            original = lab.path.read_bytes()

            result = lab.check(actual)
            assert result.returncode == 0, (actual, result)
            assert lab.path.read_bytes() == original, (actual, 'control changed source')

            for requested in KINDS:
                if requested == actual:
                    continue
                result = lab.check(requested)
                assert result.returncode != 0, (actual, requested, result)
                assert lab.path.read_bytes() == original, (actual, requested, 'source changed')

            result = lab.check(actual)
            assert result.returncode == 0, (actual, result)
            assert lab.path.read_bytes() == original, (actual, 'control changed source')


if __name__ == '__main__':
    main()
