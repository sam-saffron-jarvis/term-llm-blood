from ask_driver import Ask

for key, fragment, tools in [('commit-message','You are a commit message writer', {'shell', 'read_file'}),
                             ('planner','You are a planning specialist', {'shell', 'initiate_handover'})]:
    files={'.git/COMMIT_EDITMSG':'original', '.git/GITGUI_MSG':'untouched'}
    with Ask(['@'+key], files=files) as f:
        assert f.finish() == 0, f.stderr
        req, = f.requests
        assert fragment in req['messages'][0]['content']
        names = {entry['function']['name'] for entry in req['tools']}
        assert tools <= names and 'set_commit_message' not in names, names
        for name, text in files.items():
            assert (f.root/name).read_text() == text
print('OK: built-in roles without completion hooks')
