# Porting campaign

Work proceeds in order. A stage is complete only when the executable demonstrates the behavior. A narrower slice is recorded as such. Commits are the implementation history; this page is the current handoff.

| Stage | User-visible exit test | State |
| --- | --- | --- |
| S52 · starting point | After opt-in, launch a single tool-less worker and a board-only team from native chat | Previously verified on 0.0.25 |
| B0 · toolchain | Rebuild on Blood 0.0.28, preserve the inherited test suite | Verified |
| B1 · readers | A child and a team can find and read real files under an approved root, without write access | In progress |
| B2 · builders | Isolated workers can edit and test with approval, returning verified patches without changing the parent tree | Queued |
| B3 · orchestration | Route individual members, steer a running job, receive completion asynchronously and recover interrupted work | Queued |
| B4 · agent compatibility | Run ordinary profiles, skills, custom tools, memory writes, session search and Code Mode including swarm.run | Queued |
| B5 · continuity | Compact, restart and resume a tool-using session without duplicating actions or losing context | Queued |
| B6 · web | Existing frontend talks to Blood with tool decisions, uploads, reattachment and child activity | Queued |
| B7 · automation | Execute agent jobs, background work and notifications with accurate lifecycle and delivery outcomes | Queued |
| B8 · independence | Exercise the supported workflows from an extracted package with neither Go nor Go helpers available | Queued |

## Acceptance

- Sol Medium workers collaborate on a shared board. Astra High owns integration. Review is independent of implementation.
- Keep the upstream configuration format and explicit approval and model restrictions. No new port-only YAML keys.
- For a parity claim run the same executable-level journey on Go, the prior Blood release and the candidate. Record what differs; a mock or a nearby command is not evidence of parity.
- Run native tests and CLI regressions, check the extracted package, rehearse rollback and smoke-test any installed CLI. Keep generated binaries, user configuration and test transcripts out of Git.

## B0 · SDK upgrade

The Linux x86-64 SDK archive for 0.0.28 matched the release SHA-256 `6722f48ec0407017595c0539682077132385607710f1657e3766884a6483365b`. The manifest now supplies an explicit source for three existing grants without adding capabilities. Five locked packages point at `anomalyco/blood` revision `c3b7430d145ebedb7248e0b92a86780d14c8c211`. The CLI and ACP client report 0.0.28.

The optimized build passed 1,244 native tests, 961 executable scripts and the configuration, exec, ask and historical Go controls. One preceding run timed out at `/quit` in `test_n04_chat_skill.py`. The same executable passed that script three times in isolation and passed the full rerun. No test was changed. The cause of that intermittent timeout is not established.

A clean GitHub clone without the two Go helpers also passed the native suite and S52 PTY journey. Fetching dependencies before the frozen check populated the empty cache without modifying the lockfile. The extracted package and installed CLI passed both S52 scripts. Rollback to S52 was exercised, including a real automatic rollback when the smoke harness set an incorrect launcher home.
