# Working on this repo

This project's development follows the `feature-branch-workflow` skill in the default profile
(load it on demand with `skill_view`). It is a document for agents doing feature work here, not
part of the worker profile.

- Short topic branches, one logical change, micro-commits.
- Non-strict red-green: test commits before implementation commits in history; prove each red on
  an isolated `git worktree` checkout of the red commit, failing for the intended reason; the
  implementation commit is what turns it green.
- Prototypes may inform test selection; they are not the red and not the implementation.
- Corrections and contained refactors are fixups folded with `rebase -i --autosquash`.
  Non-fixup refactor commits are fine when they expand what the overall diff touches.
- LKML-style commit messages: imperative subject, blank line, why-body, honest trailers.
- `python3 -m unittest discover -s tests` before pushing; run it again after the final autosquash.

Keep the profile itself minimal: anything added to `SOUL.md`, `config.yaml`, or
`distribution_owned` raises every worker's fixed prompt. Worker guidance belongs in the
`plugins/worker-guidance` callable, where code can decide what to include; dev content belongs
here, in `scripts/`, `patches/`, or `tests/`.
