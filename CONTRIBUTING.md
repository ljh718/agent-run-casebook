# Contributing to Agent Run Casebook

Thanks for helping. This is a solo-maintained project, so the rules below are kept short on purpose — following them is the fastest way to get a change merged.

Issues and pull requests can be in English or Chinese（可以中文）.

## Ground rules

- **Runtime is Python 3.10+ standard library only.** A new third-party dependency must be optional, declared in `requirements.txt`, and degrade into a clear error (a non-zero exit with an actionable message) when it is missing — never a traceback or a silent wrong result.
- **Products stay static and safe**: no JavaScript, no external requests, inline CSS, strict CSP, every field HTML-escaped.
- **Deterministic builds**: the same input must produce byte-identical output. No wall-clock time, no randomness, no environment-dependent values (library names, paths, locales) in `casebook.html`, `casebook.md` or `run.json`.
- **Evidence is decided by code.** Never let narrative text add facts, metrics or evidence levels.
- **Privacy**: only process the file the user passes. Never scan home directories. Redaction stays a fail-closed gate.
- **Stay anonymous in the repo and products**: author is `arc-dev`. Do not add real names, usernames or identifying details.

## Development setup

```bash
git clone https://github.com/ljh718/agent-run-casebook.git
cd agent-run-casebook

python -m unittest discover -s tests   # unit tests
python scripts/casebook.py --selftest  # built-in redaction / escaping / evidence vectors
python scripts/casebook.py --fixtures  # end-to-end fixtures, good and bad inputs
python scripts/casebook.py --canaries  # real-corpus canaries (a no-op until one is committed)
```

CI runs the same commands on Python 3.10–3.14; the canary regression is a separate job that only runs once a canary exists in `tests/real-corpus/`. Everything must be green before a PR is merged.

### The bundle copy

`dsh-bundle/skill/` is a verbatim copy of the skill directory used for offline installs. If you change anything in `scripts/`, `tests/`, `references/`, `assets/`, `examples/`, `SKILL.md`, `CHANGELOG.md` or `requirements.txt`, copy the changed files over so the two trees stay identical.

## Reporting a bug

Open an issue with:

1. The command you ran and the exit code (`3` unrecognized input, `4` validation failed, `5` redaction hard gate, `6` build error).
2. What you expected and what happened.
3. The input format (DSH `/export` ZIP, DSH JSONL, Claude Code JSONL, Markdown…) and which agent / version produced it.
4. A **redacted** sample if the bug is about parsing. Do not paste raw session logs — they usually contain more than you think. Run the sample through the shape-preserving canary tool first:

   ```bash
   python scripts/make_canary.py your-session.jsonl --out canary.jsonl
   ```

   It keeps the record structure — keys, nesting, enum values, and the pairing between call ids — and replaces every content string, which is exactly what we need to reproduce parser bugs. Only the file you pass is read. Before writing anything it checks its own output against a whitelist of placeholder shapes and runs the project's residual scan; if anything else survives it writes nothing. Keys and enum-like values are kept by design, so give the canary a quick look before attaching it.

## Adding support for a new agent's session format

New input formats are welcome. Keep each adapter to one module that follows the shape of `scripts/dsh_events.py`:

1. **Sniff** (`normalize.detect_input`): recognise the format from the first few lines using a key combination that is specific to it. Do not rely on file names alone.
2. **Map** (new `scripts/<format>_events.py`): turn each record into the internal event types (`user`, `assistant`, `tool_call`, `tool_result`, `check`, `automation`, `deliverable`, `title`). Unknown record types must become a warning plus a source reference — never a crash, never a guess.
3. **Register**: add the new kind to `SOURCE_KINDS` in `scripts/runmodel.py` and a locked contract version for the adapter (e.g. `cc-jsonl-1`); unknown versions degrade with a `CONTRACT_VERSION_MISMATCH` warning.
4. **Decide what is *not* read**: system / developer records and hidden reasoning are excluded and counted. Metrics (tokens, cost, duration) are only reported when the log actually carries them — never estimated. If only some tool results should count as verification records (the Claude Code and Antigravity adapters count command runs only), mark the others `is_verification=False` and state the rule in `runmodel.VERIFICATION_SCOPE_NOTES` so the page shows it.
5. **Tests and fixtures**: a good fixture, a bad fixture (malformed lines, unknown types), a case in `tests/fixtures/fixtures.json`, and a canary produced from a real file that documents the observed shape. Keep the canary under `tests/real-corpus/` and register it in `tests/real-corpus/manifest.json` with the `kind`, `contract_version` and minimum counts the tool's `解析检查` line prints, so `python scripts/casebook.py --canaries` keeps parsing it on every CI run.
6. **Docs**: a mapping table in `references/<format>.md`, the supported-inputs table in both READMEs, and the trigger description in `SKILL.md` so agents actually invoke the skill for the new format.

## Pull request checklist

- [ ] `unittest`, `--selftest` and `--fixtures` all pass locally; `--canaries` passes when a canary is committed.
- [ ] New behaviour has a test; parser changes have a fixture, and a real-world canary when one is available.
- [ ] No new required dependency; optional ones degrade clearly.
- [ ] Products stay deterministic and JS-free.
- [ ] `CHANGELOG.md` updated; docs in both READMEs and `references/` updated where behaviour changed.
- [ ] `dsh-bundle/skill/` copy in sync.
- [ ] No personal information in code, docs, fixtures or commit messages.

## Commit messages

Short, imperative, in the style of the existing history (Chinese is fine). Describe the *why* for anything that is not obvious from the diff.

## Roadmap and non-goals

Frame-by-frame replay, cross-agent benchmarking, daily digests, auto-publishing, reading live sessions and scoring agent behaviour are out of scope by decision. If you think one of these should be reconsidered, open an issue with what changed in the landscape to justify it.
