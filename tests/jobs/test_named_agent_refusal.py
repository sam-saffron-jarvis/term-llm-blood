"""Completed refusals cost a turn, unlike a truncated or cancelled exchange."""
import json
import sys

from named_agent_job_fixture import FINAL_USAGE, READ_USAGE, Fixture


PARTIAL = 'private-preliminary-content'
REFUSAL = 'private-provider-refusal'


class RefusingPeer(Fixture):
    def __init__(self, binary, turn, mode):
        self.turn = turn
        self.mode = mode
        super().__init__(binary, hold='after_read' if mode == 'cancel' else None)

    def reply(self, body, index):
        # Validate the actual installed system prompt, inventory and (turn 2)
        # adjacent tool receipt with the withheld value before replying.
        reply = super().reply(body, index)
        assert index < self.turn
        return PARTIAL if index + 1 == self.turn else reply

    def stream(self, reply, index):
        frames = list(super().stream(reply, index))
        if index + 1 < self.turn:
            return frames
        # Keep the normal split content and measured usage, but deliver a
        # refusal before the final stop. The truncated variant lacks [DONE].
        refusal = json.loads(frames[0][len(b'data: '):])
        refusal['choices'][0]['delta'] = {'refusal': REFUSAL}
        frames.insert(2, b'data: ' + json.dumps(refusal).encode() + b'\n\n')
        return frames[:-1] if self.mode == 'truncated' else frames


def check(binary, turn, mode):
    with RefusingPeer(binary, turn, mode) as fx:
        job = fx.create(fx.job('refusal'))
        rid = fx.trigger(job['id'])['id']
        if mode == 'cancel':
            fx.wait_held()
            assert fx.cli_json('run', 'cancel', rid)['status'] in ('cancel_requested', 'cancelled')
            fx.wait_disconnected()
        run = fx.wait(rid)
        events = fx.run_events(rid)
        status = 'cancelled' if mode == 'cancel' else 'failed'
        assert run['status'] == status and run['error'], status
        assert run['exit_reason'] == ('cancelled' if mode == 'cancel' else 'exception')
        assert not any(run.get(k) for k in ('response', 'stdout', 'stderr', 'thinking'))
        assert len(fx.requests) == turn
        wire = json.dumps([run, events, fx.cli_json('runs', job['id'], '--json')])
        assert all(value not in wire for value in (REFUSAL, PARTIAL, fx.read_value))
        kinds = [e['event_type'] for e in events]
        assert kinds.count('phase') == turn and kinds.count('tool_end') == turn - 1
        assert kinds[-1] == status and kinds.count(status) == 1
        terminal = events[-1]['data']
        turns = [e['data'] for e in events if e['event_type'] == 'turn_complete']
        expected = [READ_USAGE] * (turn - 1)
        if mode == 'complete':
            expected.append(FINAL_USAGE)
        observed = [(e['turn'], e['input_tokens'], e['output_tokens']) for e in turns]
        assert observed == [(i, *usage) for i, usage in enumerate(expected, 1)], (
            mode, turn, observed, run.get('turn_count'), run.get('input_tokens'), run.get('output_tokens'))
        assert run['turn_count'] == terminal['turn_count'] == len(expected)
        for i, key in enumerate(('input_tokens', 'output_tokens')):
            if mode == 'complete':
                assert run[key] == terminal[key] == sum(pair[i] for pair in expected)
            else:
                assert key not in terminal and not run.get(key)
        print(f'OK: {mode} turn {turn}, completed={len(expected)}, '
              f"usage={terminal.get('input_tokens')}/{terminal.get('output_tokens')}, no output")


if __name__ == '__main__':
    for turn, mode in [(1, 'complete'), (2, 'complete'), (2, 'truncated'), (2, 'cancel')]:
        check(sys.argv[1], turn, mode)
