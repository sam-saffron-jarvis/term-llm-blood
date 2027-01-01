from ask_driver import Ask

for key, fragment in [('commit-message','You are a commit message writer'), ('planner','You are a planning specialist')]:
    files={'.git/COMMIT_EDITMSG':'original', '.git/GITGUI_MSG':'untouched'}
    with Ask(['@'+key], files=files) as f:
        assert f.finish() == 0, f.stderr
        req, = f.requests
        assert fragment in req['messages'][0]['content'] and not req.get('tools')
        for name, text in files.items():
            assert (f.root/name).read_text() == text
print('OK: built-in roles without completion hooks')
