"""Shared isolated loopback Responses peer and real PTY assertions for background teams."""

import json

from readers_fixture import ReadersFixture, READERS, WORKSPACE, calls, has_result, last_user, replay
from swarm_fixture import RESPONSES_PATH
from teams_fixture import MODEL, STARTUP_PROMPT, result, tool_names


class BackgroundFixture(ReadersFixture):
    """Script reply(body, zero_based_index) concurrently in a fresh fixture home.

    Requests are snapshots of the JSON actually sent to the loopback peer.
    Classify workers by prompt or by tool roster; do not depend on their order
    of arrival. Use bounded Events to hold replies while exercising the PTY.
    """

    def __init__(self, binary, reply, *, allowed_models=('gpt-6.2-sol', 'gpt-6.3-astra'),
                 **options):
        super().__init__(binary, reply, allowed_models=allowed_models, **options)

    def wait_posts(self, count, timeout=6):
        """Wait for at least count parsed POSTs, returning a request snapshot."""
        if count > 0:
            self.wait_request(count - 1, timeout=timeout)
        return self.requests


def opt_in(tty, fixture, *, decision=b'a'):
    """Opt into background work (or choose y for legacy delegation when comparing with the previous build)."""
    tty.expect('Enter or Esc declines')
    screen = tty.screen()
    for name in (*READERS, 'spawn_agent', 'continue_agent', 'swarm_run'):
        assert name in screen, screen
    if decision == b'a':
        assert 'a Advanced' in screen and 'exact ChatGPT route pins' in screen, screen
    assert fixture.posts == 0, 'inference before startup consent'
    tty.send(decision)
    tty.expect_idle(timeout=5)
    assert fixture.posts == 0, 'inference on startup consent alone'


def approve_route(tty, fixture, name, args, expected_posts, *, contains=(), ordered=(), decision=b'y'):
    """Verify exact arguments, trusted scope, and no early inference, then decide."""
    title, hint = f'Allow {name}?', 'y/n (Esc denies)'
    tty.expect(title, timeout=7)
    tty.expect(hint, timeout=3)
    modal = tty.screen().rsplit(title, 1)[1].split(hint, 1)[0]
    displayed, marker, scope = modal.partition('Scope:')
    assert marker and scope.strip() and 'Arguments:' in displayed, modal
    # Screen.text() strips trailing spaces, including JSON string spaces at
    # a wrap. Read the actual cells; the final column is reserved by the modal.
    rows = [''.join(row) for row in tty.frame.cells]
    lines = [line[2:-1] for line in rows if line.startswith('| ')]
    assert json.loads(''.join(lines)) == (args() if callable(args) else args), modal
    # A route in model-supplied Arguments is not evidence that the trusted
    # effective scope (after applying all policy) confirmed that same route.
    for expected in contains:
        assert expected in scope, (expected, scope)
    pos = 0
    for expected in ordered:
        found = scope.find(expected, pos)
        assert found >= 0, (ordered, scope)
        pos = found + len(expected)
    tty.read(.12)
    assert fixture.posts == expected_posts, (name, 'inference before approval', fixture.posts)
    tty.send(decision)
    return scope


def wire_route(body, model, effort=None):
    """Assert the concrete Responses wire model and reasoning effort, not a receipt."""
    model = model.removeprefix('chatgpt:')
    if effort is None:
        model, effort = model.rsplit('-', 1)
    assert body['model'] == model, body['model']
    assert body.get('reasoning', {}).get('effort') == effort, body.get('reasoning')
    assert body['stream'] is True, body.get('stream')
