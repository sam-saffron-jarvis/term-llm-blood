# Porting campaign

Work proceeds in order. A stage is complete only when the executable demonstrates the behavior. A narrower slice is recorded as such. Commits are the implementation history; this page is the current handoff.

| Stage | User-visible exit test | State |
| --- | --- | --- |
| S52 · starting point | After opt-in, launch a single tool-less worker and a board-only team from native chat | Previously verified on 0.0.25 |
| B0 · toolchain | Rebuild on Blood 0.0.28, preserve the inherited test suite | In progress |
| B1 · readers | A child and a team can find and read real files under an approved root, without write access | Next |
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
