#!/usr/bin/env python3
import sys
from http import HTTPStatus

from jobs_fixture import Jobs


def main():
    with Jobs(sys.argv[1]) as fixture:
        for flags, query in (
            ((), ""),
            (("--cancel-active",), "?cancel_active=true"),
        ):
            for status in (HTTPStatus.OK, HTTPStatus.SERVICE_UNAVAILABLE):
                fixture.status = status
                before = len(fixture.requests)
                result = fixture.run("delete", "job_1", *flags)
                assert (result.returncode == 0) == (status == HTTPStatus.OK), (
                    flags, status, result
                )
                requests = fixture.requests[before:]
                assert len(requests) == 1, (flags, status, requests)
                request = requests[0]
                assert request["method"] == "DELETE", request
                assert request["path"] == f"/ui/v2/jobs/job_1{query}", request
                assert request["body"] is None, request


if __name__ == "__main__":
    main()
