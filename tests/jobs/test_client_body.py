import sys

from jobs_fixture import Jobs


with Jobs(sys.argv[1]) as f:
    # Updating by name would normally require an HTTP lookup before the write.
    f.jobs = [{'id': 'job_1', 'name': 'sample', 'created_at': '2026-01-02T03:04:05Z'}]
    missing = f.root / 'missing-job.json'
    nonobject = f.root / 'nonobject.yaml'
    nonobject.write_text('- item\n', encoding='utf-8')
    cases = [
        ('JSON array', ('--data', '[]'), ''),
        ('JSON string', ('--data', '"sample"'), ''),
        ('JSON number', ('--data', '42'), ''),
        ('JSON null', ('--data', 'null'), ''),
        ('truncated inline JSON', ('--data', '{"name": "sample"'), ''),
        ('truncated stdin JSON', (), '{"name":'),
        ('YAML sequence file', ('--file', str(nonobject)), ''),
        ('missing file', ('--file', str(missing)), ''),
    ]
    for command in [('create',), ('update', 'sample')]:
        for label, flags, stdin in cases:
            result = f.run(*command, *flags, stdin=stdin)
            assert not f.requests, (command, label, f.requests)
            assert result.returncode != 0, (command, label, result.stdout)
