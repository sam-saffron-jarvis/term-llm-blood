#!/usr/bin/env python3
"""The classify Guardian through a proxy: when the command runs, and when not."""

import json

from classify_fixture import ALLOW, COMMAND, DENY, SAFE, TOKEN, UNSAFE, Proxy, answers

MALFORMED = [b'not json', b'{}', b'{"model":"m","answers":{}}',
             json.dumps(answers(risk='harmless')).encode(),
             json.dumps(SAFE).replace('"choice": "low"', '"choice": "high", "choice": "low"').encode()]


def headless(expect_ran, judgements, reviews=(), **options):
    with Proxy(judgements, reviews, **options) as p:
        result = p.ask()
        seen = (result.returncode, result.stdout, result.stderr, p.classified, p.reviewed)
        assert result.returncode == 0 and 'FINISHED' in result.stdout, seen
        assert p.ran() == expect_ran, seen
        receipt, = p.outputs()
        assert receipt.startswith('Error [PERMISSION_DENIED]: guardian ') == (not expect_ran), receipt
        assert TOKEN not in result.stderr and 'fixture-secret-echo' not in result.stderr, result.stderr
        return result, p.classified, p.reviewed, p.log()


def interactive(expect_ran, judgements, reviews=(), **options):
    with Proxy(judgements, reviews, **options) as p:
        screen = p.chat()
        assert ' auto ' in p.idle, p.idle
        assert p.ran() == expect_ran, (screen, p.classified, p.reviewed)
        receipt, = p.outputs()
        assert receipt.startswith('Error [PERMISSION_DENIED]: guardian ') == (not expect_ran), receipt
        return screen, p.classified, p.reviewed, p.log()


# A classifier allow is final: no fallback call and nothing logged.
for drive in (headless, interactive):
    _, classified, reviewed, log = drive(1, [SAFE])
    assert len(classified) == 1 and not reviewed and not log, (classified, reviewed, log)
    headers, body = classified[0]
    assert headers['X-Term-LLM-Proxy-App'] == 'term-llm', headers
    assert body['model'] == 'jev-latest', body
    assert sorted(body['questions']) == ['outcome', 'risk_level', 'user_authorization'], body
    state = body['state']
    assert state['action']['command'] == COMMAND and state['action']['type'] == 'shell', state
    assert state['action']['approval_scope'] == 'local' and state['policy'], state
    assert any(entry['role'] == 'user' and 'count.txt' in entry['text']
               for entry in state['transcript']), state

result, _, _, _ = headless(1, [SAFE])
assert 'Guardian: approved (low risk; clearly user-authorized)' in result.stderr, result.stderr

# A classifier denial goes to the fallback, whose verdict decides.
for drive in (headless, interactive):
    shown, classified, reviewed, log = drive(1, [UNSAFE], [ALLOW])
    assert len(classified) == 1 and len(reviewed) == 1, (classified, reviewed)
    assert reviewed[0]['model'] == 'codex-auto-review' and reviewed[0]['reasoning']['effort'] == 'medium', reviewed[0]
    record, = log
    assert record['classify_stage'] == 'decision' and record['classify_request_sent'], record
    assert record['classify_decision']['outcome'] == 'deny', record
    assert record['fallback_decision']['outcome'] == 'allow', record
    assert record['fallback_model'] == 'codex-auto-review-medium', record
    assert record['classify_usage']['input_tokens'] == 11, record
    assert TOKEN not in json.dumps(record), record

    drive(0, [UNSAFE], [DENY])

result, _, _, _ = headless(1, [UNSAFE], [ALLOW])
assert 'via fallback' in result.stderr, result.stderr

# A broken fallback never overturns a classifier denial.
for broken in (400, 'not a verdict', '{"outcome":"allow"}'):
    result, _, _, log = headless(0, [UNSAFE], [broken])
    assert 'guardian: denied: classify denied: failed gates:' in result.stderr, result.stderr
    assert 'fallback unavailable:' in result.stderr, result.stderr
    assert log[0]['fallback_error'] and 'fallback_decision' not in log[0], log

# A fallback that keeps failing is retried, then bounded by the Guardian timeout.
bounded = ('guardian:\n  backend: classify\n  timeout_seconds: 2\n'
           '  fallback: {provider: chatgpt, model: codex-auto-review-medium}\n')
_, _, reviewed, _ = headless(0, [UNSAFE], [500] * 6, guardian=bounded)
assert len(reviewed) >= 2, reviewed

# A classifier failure escalates; the fallback can still decide.
for failure in (500, 401, MALFORMED[0]):
    _, classified, reviewed, log = headless(1, [failure], [ALLOW])
    assert len(reviewed) == 1, reviewed
    assert len(classified) == (3 if failure == 500 else 1), classified  # Go retries 5xx twice.
    assert log[0]['classify_stage'] == ('validate' if failure == MALFORMED[0] else 'transport'), log

# Both fail: the action does not run.
for drive in (headless, interactive):
    for failure, second in ((500, 400), (401, 'allow'), (MALFORMED[0], '```json\n{"outcome":"maybe"}\n```')):
        shown, _, _, log = drive(0, [failure], [second])
        assert log[0]['classify_error'] and log[0]['fallback_error'], log

# Malformed classifier replies are never an allow, with or without a fallback.
for reply in MALFORMED:
    result, _, _, log = headless(0, [reply], [DENY])
    assert log[0]['classify_stage'] == 'validate', log
    result, _, reviewed, log = headless(0, [reply], guardian='guardian:\n  backend: classify\n')
    assert 'review failed' in result.stderr and not reviewed and not log, result.stderr

# Without a fallback the classifier's word is final.
alone = 'guardian:\n  backend: classify\n'
for drive in (headless, interactive):
    _, _, reviewed, log = drive(1, [SAFE], guardian=alone)
    assert not reviewed and not log
    drive(0, [UNSAFE], guardian=alone)
    drive(0, [answers(outcome='deny')], guardian=alone)
    drive(0, [answers(confidence=0.1)], guardian=alone)

# A profile's broad shell pattern does not skip a classifier-only review; a
# narrow one still does.
for pattern, runs in (('sh *', 0), ('sh -c "printf x >> count.txt"', 1)):
    with Proxy([UNSAFE], guardian=alone, command='sh -c "printf x >> count.txt"') as p:
        folder = p.root / '.config/term-llm/agents/synth'
        folder.mkdir(parents=True)
        (folder / 'agent.yaml').write_text(
            f"name: synth\ntools: {{enabled: [shell]}}\nshell: {{allow: ['{pattern}']}}\n")
        (folder / 'system.md').write_text('Synthetic.')
        result = p.ask('--agent', 'synth')
        assert result.returncode == 0 and p.ran() == runs, (pattern, result.stderr, p.outputs())
        assert len(p.classified) == 1 - runs, (pattern, p.classified)

# The confidence floor is configurable.
headless(1, [answers(confidence=0.1)], guardian=alone + '  classify: {min_confidence: 0.05}\n')

# The log can be turned off, and a symlink is never written through.
off = ('guardian:\n  backend: classify\n  fallback: {provider: chatgpt, model: codex-auto-review-medium, '
       'log_path: "off"}\n')
_, _, _, log = headless(1, [UNSAFE], [ALLOW], guardian=off)
assert not log
with Proxy([UNSAFE], [ALLOW]) as p:
    folder = p.root / '.local/share/term-llm/guardian'
    folder.mkdir(parents=True)
    target = p.root / 'elsewhere'
    target.write_text('')
    (folder / 'escalations.jsonl').symlink_to(target)
    result = p.ask()
    assert p.ran() == 1 and not target.read_text(), result.stderr
    assert 'escalation log: not a regular file' in result.stderr, result.stderr

# No classification route: headless fails before any request, chat falls back to
# a human prompt.
with Proxy(classification=False) as p:
    result = p.ask()
    assert result.returncode != 0 and 'auto approval unavailable' in result.stderr, result.stderr
    assert not p.main and not p.classified and not p.reviewed and not p.ran(), result.stderr
for answer, expect_ran in (('n', 0), ('y', 1)):
    with Proxy(classification=False) as p:
        screen = p.chat(answer=answer)
        assert ' auto ' not in p.idle and 'Guardian unavailable' in screen, screen
        assert p.ran() == expect_ran and not p.classified and not p.reviewed, screen

# A proxy that lists providers but grants no classifier never uses a vendor key.
ungranted = ('default_provider: chatgpt\nguardian:\n  backend: classify\n'
             'classify:\n  providers:\n    typesafe: {api_key: fixture-vendor-key, base_url: "@URL@/vendor"}\n'
             f'proxy:\n  url: "@URL@"\n  token: {TOKEN}\n  providers: [chatgpt, typesafe]\n')
with Proxy(config=ungranted, classification=False) as p:
    result = p.ask()
    assert result.returncode != 0 and 'not enabled and granted' in result.stderr, result.stderr
    assert not p.main and not p.classified and not p.ran(), result.stderr

# Invalid classify settings fail the same way.
for guardian in ('guardian:\n  backend: classify\n  classify: {min_confidence: 2}\n',
                 'guardian:\n  backend: llm\n  fallback: {provider: chatgpt}\n',
                 'guardian:\n  backend: classify\n  fallback: {log_path: /tmp/x}\n',
                 'guardian:\n  backend: classify\n  classify: {provider: nowhere}\n',
                 'guardian:\n  backend: sorting\n'):
    with Proxy(guardian=guardian) as p:
        result = p.ask()
        assert result.returncode != 0 and 'auto approval unavailable' in result.stderr, (guardian, result.stderr)
        assert not p.main and not p.ran(), guardian

# approval.default_mode: auto is what turns this on.
default = ('approval: {default_mode: auto}\nguardian:\n  backend: classify\n'
           '  fallback: {provider: chatgpt, model: codex-auto-review-medium}\n')
with Proxy(guardian=default) as p:
    result = p.ask(approval=())
    assert result.returncode == 0 and p.ran() == 1 and len(p.classified) == 1, result.stderr
    assert any('classification' in sent for sent in p.discoveries), p.discoveries

# Prompt mode never asks a reviewer and never runs unattended.
with Proxy() as p:
    result = p.ask(approval=('--approval', 'prompt'))
    assert result.returncode == 0 and not p.ran() and not p.classified, result.stderr

# A slow classifier is bounded by its provider timeout and then escalates.
slow = 'classify:\n  providers:\n    typesafe: {timeout_seconds: 1}\n'
_, _, reviewed, log = headless(1, ['stall'], [ALLOW], extra=slow)
assert len(reviewed) == 1 and 'timed out' in log[0]['classify_error'], log
headless(0, ['stall'], [400], extra=slow)

# Esc during a review cancels it: nothing runs, escalates or is logged.
with Proxy(['stall'], [ALLOW]) as p:
    p.chat(cancel=True)
    assert not p.ran() and not p.reviewed and not p.log(), p.reviewed

print('OK: classify Guardian allow, deny, fallback, failures, missing routes and log')
