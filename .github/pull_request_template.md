<!-- Thanks. PRs can be described in English or Chinese（可以中文）。 -->

## What changed and why

<!-- One or two sentences. If it fixes an issue, link it: Fixes #123 -->

## Checklist

- [ ] `python -m unittest discover -s tests`, `python scripts/casebook.py --selftest` and `python scripts/casebook.py --fixtures` all pass locally.
- [ ] New behaviour has a test; parser changes have a fixture (good and bad).
- [ ] No new required dependency; optional ones degrade into a clear error.
- [ ] Products stay deterministic, JavaScript-free and network-free.
- [ ] `CHANGELOG.md` updated; both READMEs and `references/` updated where behaviour changed.
- [ ] `dsh-bundle/skill/` copy is in sync with the source tree.
- [ ] No personal information in code, docs, fixtures or commit messages.
