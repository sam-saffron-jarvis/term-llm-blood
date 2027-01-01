"""Shared temporary-fixture helpers for the wave-05 child profile tests.

This is a helper module, not a standalone test. It writes only inside the
caller-supplied temporary config tree and inspects the synthetic Chat driver's
recorded loopback requests.
"""

from pathlib import Path
import time

__all__ = ['install_profile', 'wait_requests', 'tool_result']


def _write(path, content):
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif isinstance(content, str):
        path.write_text(content, encoding='utf-8')
    else:
        raise TypeError(f'expected str or bytes for {path.name}, got {type(content).__name__}')


def install_profile(config_home, name, manifest, system):
    """Write a named profile into an isolated config tree and return its dir.

    `config_home` may be the isolated XDG config root (whose `term-llm/`
    subtree holds profiles), the isolated HOME containing `.config/term-llm`,
    or the `term-llm` config directory itself. `manifest` is written verbatim
    to `agent.yaml`; a non-None `system` is written verbatim to `system.md`.
    """
    root = Path(config_home)
    if root.name == 'term-llm':
        base = root
    elif (root / '.config' / 'term-llm').is_dir():
        base = root / '.config' / 'term-llm'
    else:
        base = root / 'term-llm'
    profile = base / 'agents' / name
    profile.mkdir(parents=True, exist_ok=True)
    _write(profile / 'agent.yaml', manifest)
    if system is not None:
        _write(profile / 'system.md', system)
    return profile


def wait_requests(chat, count, timeout=8):
    """Wait until the synthetic server has recorded exactly `count` requests."""
    deadline = time.monotonic() + timeout
    while len(chat.requests) < count and time.monotonic() < deadline:
        chat.read(.02)
    assert len(chat.requests) == count, (len(chat.requests), chat.requests, chat.text[-900:])


def tool_result(request, call_id):
    """Return the single tool message content for `call_id` in a replay."""
    matches = [
        message for message in request.get('messages', [])
        if message.get('role') == 'tool' and message.get('tool_call_id') == call_id
    ]
    assert len(matches) == 1, (call_id, request.get('messages'))
    content = matches[0].get('content')
    assert isinstance(content, str), matches[0]
    return content
