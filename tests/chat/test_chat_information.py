"""Local chat information commands, with no unrequested provider calls."""

from chat_driver import Chat


def command(chat, text, expected):
    chat.send(text + '\r')
    chat.expect(expected)


def main():
    usage = {'choices': [], 'usage': {'prompt_tokens': 57, 'completion_tokens': 9,
                                      'prompt_tokens_details': {'cached_tokens': 11}}}
    with Chat(turns=[['Information reply', usage]], cols=118, rows=34) as chat:
        command(chat, '/usage extra', 'Usage: /usage')
        command(chat, '/usage', 'live usage is not supported for provider "ollama"')
        command(chat, '/cache', "cache lifetime only applies to Claude models on Anthropic's own API")
        command(chat, '/cache stats', 'Prompt Cache Keepalive')
        chat.expect('No keepalive requests recorded.')
        chat.send('q')
        command(chat, '/persistent do not dispatch', 'persistent requires gpt-6.3-astra on ChatGPT or OpenAI')
        command(chat, '/persist do not dispatch', 'Usage: /persistent <prompt>')
        command(chat, '\x1b[200~/persistent pasted do not dispatch\x1b[201~', 'Usage: /persistent <prompt>')
        command(chat, '/user', 'New turns are unattributed. Use /user NAME to set a user.')
        command(chat, '/user A.  Test', 'New turns attributed to A.  Test.')
        command(chat, '/system Keep  the clue', 'System prompt set for this session: Keep the clue')
        command(chat, '/system', 'Current system prompt: Keep the clue')
        command(chat, '/inspect', 'Inspector')
        chat.expect('Keep the clue')
        chat.send('q')
        command(chat, '/stats', 'Chat Stats')
        chat.expect('Current Context / Window Pressure')
        assert chat.requests == [], chat.requests
        chat.send('q')
        command(chat, 'Tell me the clue', 'Information reply')
        chat.expect_idle()
        assert len(chat.requests) == 1, chat.requests
        messages = chat.requests[0]['messages']
        assert messages[0] == {'role': 'system', 'content': 'Keep the clue'}, messages
        assert messages[-1] == {'role': 'user', 'content': 'Tell me the clue'}, messages
        command(chat, '/stats', 'Chat Stats')
        chat.expect('Input tokens:       57')
        chat.expect('Cache read tokens:  11')
        chat.expect('Output tokens:      9')
        chat.expect('User turns:         1')
        chat.send('q')
        command(chat, '/user off', 'New turns are unattributed.')
        assert len(chat.requests) == 1, chat.requests
        assert chat.quit() == 0


if __name__ == '__main__':
    main()
