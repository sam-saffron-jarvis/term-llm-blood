#!/usr/bin/env python3
"""Go sessioninputs.ResolvePrompt precedence through both interactive adapters."""

from ask_driver import Ask
from chat_driver import Chat


PROJECT = "Project instructions keep literal {{platform}}."
QUESTION = "What is the fixture?"
REPLY = "Fixture answer."


def system_text(request):
    return [msg["content"] for msg in request["messages"] if msg["role"] == "system"]


def ask_system(*extra):
    with Ask(args=("-p", "ollama:fixture", "@developer", "--yolo", "--tools=read_file", "--skills=none", *extra),
             question=QUESTION, files={"AGENTS.md": PROJECT}, turns=[[REPLY]], gap=0) as ask:
        assert ask.finish(timeout=5) == 0, (ask.stdout, ask.stderr)
        request, = ask.requests
        return system_text(request)


def chat_system(*extra):
    with Chat(args=("-p", "ollama:fixture", "@developer", "--yolo", "--tools=read_file", "--skills=none", *extra),
              turns=[[REPLY]], gap=0, files={"AGENTS.md": PROJECT}) as chat:
        chat.send(QUESTION + "\r")
        chat.expect(REPLY, timeout=5)
        chat.read(.25)
        assert chat.quit() == 0, chat.text[-900:]
        request, = chat.requests
        return system_text(request)


def check():
    for launch, platform in [(ask_system, "console"), (chat_system, "chat")]:
        prompt, = launch()
        assert prompt.startswith("You are a developer agent"), prompt
        assert prompt.endswith("\n\n---\n\n" + PROJECT) and prompt.count(PROJECT) == 1, prompt
        assert launch("--system-message=explicit {{platform}}") == [f"explicit {platform}"]
        assert launch("--system-message=") == []


if __name__ == "__main__":
    check()
    print("OK: ask and chat system prompt order, literal project text and CLI precedence")
