"""Validate the pinned Go conversation-start framing before extracting user text."""
import re


# Go llm/conversation_start.go:14–29 and providers/opencompat/compat_messages.go.
START = re.compile(
    r'Conversation started at \d{4}-\d{2}-\d{2} \d{2}:\d{2} [^\n]+ '
    r'\(UTC[+-]\d{2}:\d{2}\)\. This timestamp is fixed and does not update during the conversation\.'
)


def authored_user(content, *, plan=False):
    frame, marker, authored = content.partition('\n</developer>\n\n')
    assert marker and frame.startswith('<developer>\n'), content
    start, sep, instructions = frame[len('<developer>\n'):].partition('\n\n')
    assert START.fullmatch(start), start
    assert bool(sep) == plan, frame
    if plan:
        assert instructions.startswith('<update_plan_guidance>\nUse update_plan '), instructions
        assert instructions.endswith('\n</update_plan_guidance>'), instructions
    return authored


def offers_plan(request):
    return any(tool.get('function', tool).get('name') == 'update_plan'
               for tool in request.get('tools', ()))
