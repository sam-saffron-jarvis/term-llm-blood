# B6b — files and images in a named Web agent

B6b adds local attachments to the existing B6a bearer-authenticated named agent at `/chat/`. It uses the unchanged Go browser frontend and the Blood server. It does not enable attachments in ordinary no-agent Web mode, the terminal, the stateless API, or linked-device mode. It adds no YAML keys and grants no new tools or workspace permissions.

## Start the server and send a file

Use an installed agent name (`NAME` below), a private local configuration and session store, and a dedicated workspace separate from that store. Install the existing agent under `$XDG_CONFIG_HOME/term-llm/agents/NAME/` (or `~/.config/term-llm/agents/NAME/`) with `agent.yaml` and optional `system.md`. B6a's existing agent settings and restrictions apply: the installed agent must allow an eligible local reader (`read_file`, `glob` or `grep`), the provider must be a loopback Chat Completions-compatible Ollama route, and the token must already be set privately in `TERM_LLM_SERVE_TOKEN`. From the workspace:

```sh
/absolute/path/to/term-llm serve web --host 127.0.0.1 --port 8080 \
  --base-path /chat --auth bearer --agent NAME --approval prompt \
  --read-dir "$(pwd -P)"
```

1. Open `http://127.0.0.1:8080/chat/`. Connect using the **Server token** field. Do not put the token in a URL, prompt, or attachment.
2. Choose **Add → Upload file**. Select a nonempty UTF-8 `.txt` file or a valid `.png` image. You can select both in the same message. Wait for the filename chips to finish uploading. The chooser is only a hint: the server checks the actual upload. Renaming an unsupported file does not make it valid.
3. Add your prompt and click **Send**. Selecting the file sends its original bytes to the local Blood server, not to the provider. When Send is admitted, the server uses the attested upload references to send the file's text and the PNG as an image, together with the prompt, in one user turn. The installed agent's instructions remain separate. The provider can receive the same turn again as context for tool follow-ups or later messages in the conversation. Attach only content you intend to share with that provider.
4. If the agent requests a workspace read, review the target and choose **Approve** (Allow once) or **Deny**. Attaching a file does not authorize a tool, even if the attachment or prompt names a workspace path. The bytes are user input, not trusted instructions, and their filename is a display name, not a path to open. **Deny** declines the call but does not stop the response. Neither cancellation nor removal can retract data already sent to the provider.
5. Reload the same `/chat/chat/<number>` page. The completed turn shows the original names and types and can show an image preview while the upload is still available. A plain-text chip does not imply a downloadable file. Send another message on that page within the retention window; you do not need to select the files again. Reloading does not send another prompt or repeat completed tool effects.

The B6a response deadline is 120 seconds, including time spent waiting for approval. Reloading is not cancellation. Use **Stop** when available. The pinned approval dialog blocks **Stop**; to cancel a pending response, send `POST /chat/v1/responses/{response_id}/cancel` with `{}` and the bearer header. To find the ID from `/chat/chat/<number>`, first get `/chat/v1/sessions?selected_only=1&include_transcript=1&include_widget_status=1&selected_session=<number>` and read `selected_session.id`; then get `/chat/v1/sessions/<id>/state` and read `active_response_id`. Send the bearer header on those requests too. Cancelling while a call is still pending prevents that call; it cannot undo a completed read.

## Limits and retention

- **64 KiB (65,536 raw bytes)** per file; **four attachments per user turn** (up to 256 KiB raw). Plain text must be valid UTF-8 without NUL bytes. A PNG must decode successfully and be at most 2,048 pixels wide and 2,048 pixels tall (4,194,304 pixels). The decoded basename is limited to 200 UTF-8 bytes; path separators, control characters, and bidirectional formatting characters are not allowed. No JPEG, PDF, archives, audio, video, external URLs, or inline file/image fallback. The complete encoded provider request (history, JSON escaping, image base64 and tools included) must fit the existing **1 MiB** limit. If Send returns 413 at this ceiling, remove a file or shorten the prompt and retry. The remaining uploaded chips stay usable until their original pending deadline. If history leaves too little room, start a new chat. Unrelated request body limits are unchanged.
- The process keeps up to **32 uploads (2 MiB of raw file data)**, shared by pending and committed uploads. An unused upload expires **10 minutes after upload**. On admission the server binds each reference to that one session and consumes it for new sends. The bytes are available for historical context for **60 minutes from admission**, or until the server exits, whichever comes first. Expired slots are cleared on the next store operation, not by a background eraser. Refreshing or continuing a conversation does not renew an upload. Removing a draft chip is not a promise of immediate erasure from the server's pool.
- Even after cancellation or a failed send, an admitted reference cannot be submitted again. To retry, remove it and select the file again. Wait for an active response to finish before uploading. The browser may keep a local copy for an unsent draft or Retry. The server stores original bytes in RAM only. When session persistence is enabled, the private session store retains the transcript and attachment metadata, not the original attachment bytes or their preview data. The saved prompt, replies and tool history can contain quotations or other information from the file. With persistence disabled, the transcript is in memory as well. Keep the browser profile and session store private.
- The session itself follows ordinary Web session persistence; the above deadline is for attachment data. A single bearer and startup agent define this local server’s owner, not separate user identities. The composer uploads before it has a session ID; a reference can belong to only one session. The preview is returned through the bearer-authenticated transcript, not a public media URL. After expiry or restart, persistent history can still identify an attachment, but cannot restore its bytes or preview. A continuation requiring missing attachment content fails before a provider call instead of silently dropping the file. Start a new conversation and attach the original again if needed. A new login or a page refresh does not recreate an expired upload.
- If a selected file is rejected, too large, or not ready, read the composer error. The pinned frontend rounds the size limit to whole MiB in that message and may display “0 MB”; the actual byte limit is 65,536. Remove or replace an unsupported file. If the pool is full, wait for slots to expire before retrying; if an unsent reference has expired, remove and select the original again. Invalid or missing content never becomes a path read, external fetch, generic file notice, or permission request.

## Local protocol and offline verification

The browser sends the raw file to `POST /chat/uploads` with a bearer token, `Content-Type` (`text/plain` or `image/png`), `Content-Length`, and the URI-encoded basename in `X-Term-LLM-Upload-Filename`. The endpoint does not accept chunked or content-encoded uploads. A `201` reply returns the upload ID and validated filename, media type, and raw byte count. The browser sends `input_upload` parts by ID with the user prompt in `/chat/v1/responses`; the reference supplies neither path nor caller-selected metadata. Agent startup, approval, and response cancellation retain the B6a rules.

The executable tests require Linux x86-64, Python Playwright, and `/usr/bin/chromium` for the browser test. From the port directory, pass the absolute candidate executable path; the tests use disposable homes, configurations, and synthetic loopback providers:

```sh
BLOOD=/absolute/path/to/candidate/term-llm
for test in tests/test_b6b_*.py; do
  /usr/bin/python3 -B "$test" "$BLOOD" || exit 1
done
```

The Chromium test checks the complete path: pick real text and PNG files in the composer, send once, compare the text and decoded PNG received by the fixture in one user turn, reload and verify the attachment chips and decoded image, approve an actual one-time workspace read, then reload again and continue without re-uploading or re-executing that read. A second Chromium test retries three original file chips after a four-file batch exceeds the provider limit and checks no rejected request reached the provider. Separate controls exercise cancellation and approval during an attachment-bearing turn, plus process restart with retained metadata but unavailable bytes.

Run the same executable-level upload/Responses operation against all three servers. This differential exercises the browser wire protocol, not a second Chromium run:

```sh
GO=/absolute/path/to/pinned/go/term-llm
B6A=/absolute/path/to/accepted/B6a/term-llm
/usr/bin/python3 -B tests/b6b_parity.py "$GO" go
/usr/bin/python3 -B tests/b6b_parity.py "$B6A" b6a
/usr/bin/python3 -B tests/b6b_parity.py "$BLOOD" b6b
```

The positive checks compare the provider's captured inputs: the text, decoded original PNG, ordinary prompt, and installed profile on the first turn, and the retained attachment turn on same-session continuation. B6a should reject both the upload endpoint and the attachment-bearing Responses input before any attachment-related provider request, while a plain named-agent prompt still works. The pinned Go server uses the same reference protocol but supports up to 10 attachments per turn and 20 MiB per file, and stores uploads on disk. This comparison does not claim general Go upload parity.
