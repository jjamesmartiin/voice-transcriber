# Archived documentation

Historical records: completed plans, one-off audits, session handoffs and
superseded task lists. They are kept for the reasoning trail and are **not
maintained** — a statement here may describe code that has since changed.

Living documentation stays one level up in [`docs/`](../):

| Document | Topic |
| --- | --- |
| [`PLAN.md`](../PLAN.md) | The only active work list |
| [`architecture.md`](../architecture.md) | How the core, HAL and engine fit together |
| [`control_api.md`](../control_api.md) | The programmatic verb surface |
| [`TODO.md`](../TODO.md) | Limitations, open work and the verification log |
| [`releasing.md`](../releasing.md) | The release runbook and prerequisite bundles |
| [`offline_install.md`](../offline_install.md) | Installing and running with no network |

Archived here:

- `plan-*.md` — design and phasing plans whose milestones have landed.
- `audit-*.md` — dated audits of a specific change window.
- `session-summary-*.md`, `handoff.md` — agent session handoffs.
- `TODO-parity.md` — the feature-parity task list, superseded by `TODO.md`.
- `blog_post.md`, `blog_launch_plan.md`, `java-fork-plan.md`,
  `plan-crossplatform-convergence.md`, `review-checklist.md` — one-off artefacts.

Relative links inside an archived file still resolve: it refers to its own
siblings by name, and to living documents with `../`.
