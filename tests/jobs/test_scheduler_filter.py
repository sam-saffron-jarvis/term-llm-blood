import sys
from urllib.parse import urlencode

from scheduler_fixture import Scheduler, job


def check_page(s, *, run_ids, total, offset, limit, job_id=None):
    query = {"offset": offset, "limit": limit}
    if job_id is not None:
        query["job_id"] = job_id
    page = s.get("/v2/runs?" + urlencode(query))
    assert page["object"] == "list", page
    assert page["total"] == total, page
    assert page["offset"] == offset, page
    assert page["limit"] == limit, page
    assert [run["id"] for run in page["data"]] == run_ids, page
    if job_id is not None:
        assert all(run["job_id"] == job_id for run in page["data"]), page


def main(binary):
    with Scheduler(binary) as s:
        first = s.create(job(name="filter-first"))["id"]
        second = s.create(job(name="filter-second"))["id"]

        # Interleave runs so filtering must happen before offset is applied.
        older = s.trigger(first)["id"]
        s.wait(older)
        other = s.trigger(second)["id"]
        s.wait(other)
        newer = s.trigger(first)["id"]
        s.wait(newer)

        check_page(s, run_ids=[newer, other, older], total=3, offset=0, limit=10)
        check_page(s, run_ids=[newer], total=2, offset=0, limit=1, job_id=first)
        check_page(s, run_ids=[older], total=2, offset=1, limit=1, job_id=first)
        check_page(s, run_ids=[], total=2, offset=2, limit=1, job_id=first)
        check_page(s, run_ids=[other], total=1, offset=0, limit=10, job_id=second)


if __name__ == "__main__":
    main(sys.argv[1])
