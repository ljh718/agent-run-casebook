# Agent Run Casebook

**Turn one agent session log into an evidence-graded, shareable report — one offline HTML file, zero JavaScript.**

> **中文简介**：把一次 Agent 运行记录变成可核验、可分享的离线案例页。五级证据分级由脚本判定、全树脱敏、来源锚点可回溯；缺失指标不渲染、不估算。支持 DSH 导出、Claude Code 会话记录、Antigravity transcript 和结构化 Markdown。**[完整中文说明](README.zh-CN.md)**

![Screenshot of a generated casebook: task header, narrative, deliverables with evidence badges, key path, and the five-level evidence panel](docs/casebook-preview.png)

## Why not just a replay viewer?

Replay tools show *what the agent said*. Casebook shows *what it can prove*:

- **Five evidence levels, decided by code, not by the agent.** Every claim in the transcript is graded `self-report` / `tool-evidence` / `external-verification` / `unverified` / `failed` by deterministic rules over the tool and check records in the log. The agent's own narrative has no channel to upgrade a grade.
- **Missing metrics stay missing.** No tokens or cost in the log? That block is simply not rendered. Nothing is estimated. Scheduled jobs are labelled *delivered*, never *done*.
- **Shareable by default, or not at all.** The whole run model is redacted (keys, tokens, cookies, connection strings, Windows/POSIX paths, inline credentials, Chinese PII patterns) and then re-scanned by an independent detector. If anything suspicious remains, **no file is written at all**.
- **Traceable.** Every claim and deliverable links back to the exact redacted source line it came from.
- **One HTML file, no JavaScript, no network.** Inline CSS, strict CSP, every field HTML-escaped. Same input, byte-identical output.

## Supported inputs

| Source | What you feed it | Mode |
|---|---|---|
| **DSH** (DeepSeek Harness) | `/export` ZIP, `session.v2.jsonl` / `session.v4.jsonl`, or the raw `session.v4.jsonl.zstd` (multi-frame zstd) | full |
| **Claude Code** | Session JSONL from `~/.claude/projects/<project>/<session>.jsonl` | full |
| **Antigravity** (Google) | `transcript_full.jsonl` from a session's `.system_generated/logs/` directory | full |
| Structured Markdown | Any transcript with user / assistant / tool headings | text |
| Simple JSONL | `{"type":"user"\|"assistant"\|"tool"\|"check", …}` records | depends on fields present |

*full* = tool calls, results, timings and usage from the log are used; *text* = narrative only, tool statistics are not rendered. Unknown record types are kept as source references with a warning — never guessed.

zstd inputs, Claude Code sessions and Antigravity transcripts are new in **v1.3.0**. Reading `.zstd` files needs an optional zstd library (`pip install zstandard`; Python 3.14+ has one built in). Without it the tool stops with a clear message instead of failing silently. Format mapping tables: `references/dsh-export.md`, `references/claude-code-jsonl.md`, `references/antigravity-transcript.md`.

For Claude Code and Antigravity sessions only command-execution tool results (`Bash` / `run_command`) count as verification records; other tool results update the call status but never raise a claim's evidence level. The page states this next to the evidence panel.

## Output

```text
casebook.html          # offline single-file casebook (shareable)
casebook.md            # Markdown summary (shareable)
run.json               # redacted structured run model, with schema_version (shareable)
redaction-report.txt   # local audit trail, contains original sensitive snippets (do NOT share)
```

## Quick start

### 60-second demo, no input needed

```bash
git clone https://github.com/ljh718/agent-run-casebook.git
cd agent-run-casebook
python scripts/example.py --out /tmp/arc-demo      # builds the three bundled examples
xdg-open /tmp/arc-demo/01-bugfix/casebook.html     # macOS: open; Windows: start
```

### Use it where your agent runs

The folder is a [skill](SKILL.md): DSH and WorkBuddy load it from their skills directory, any agent that reads `SKILL.md` can follow it. Once installed, just say:

```text
把这个 DSH /export 导出整理成案例页。
Read this Claude Code session and turn it into an evidence-graded report.
Turn this Antigravity transcript into a casebook.
```

### Command line

Python 3.10+, standard library only.

```bash
python scripts/casebook.py all <input> --out <output-dir>

# optional: a narrative written by a model (validated against the run, never allowed to add facts)
python scripts/casebook.py all <input> --out <output-dir> --narrative narrative.json

# optional: extra terms to redact (names, company, codenames; one per line)
python scripts/casebook.py all <input> --out <output-dir> --denylist terms.txt

# self-checks
python scripts/casebook.py --selftest     # redaction / escaping / evidence / idempotency vectors
python scripts/casebook.py --fixtures     # regression fixtures (good and bad inputs)
```

Exit codes: `0` ok · `2` usage · `3` unrecognized input · `4` validation failed · `5` redaction hard gate (nothing written) · `6` build error.

## Install

| Where you are | What to do |
|---|---|
| **DSH** (recommended) | In the discovery page / market settings add the index URL below, then install **Agent Run Casebook**. Offline: use the Release tarball or `dsh-bundle/` — see [DSH-MARKET.md](DSH-MARKET.md). |
| **DSH / any agent, manual** | Copy the repository to `~/.dsh/skills/agent-run-casebook`, `~/.agents/skills/agent-run-casebook`, or `<project>/.dsh/skills/agent-run-casebook`. |
| **WorkBuddy** | Copy the repository to `~/.workbuddy/skills/agent-run-casebook`, or upload the `agent-run-casebook-openplatform-<version>.zip` from the latest Release to open.workbuddy.cn (the ZIP's first level must be `agent-run-casebook/`). |
| **Plain CLI** | `git clone` and run `python scripts/casebook.py` from anywhere; paths resolve from the script, not the working directory. |

DSH market index:

```text
https://raw.githubusercontent.com/ljh718/agent-run-casebook/main/dsh-market/index.json
```

Mirror for mainland China:

```text
https://cdn.jsdelivr.net/gh/ljh718/agent-run-casebook@main/dsh-market/index.json
```

## Layout

```text
agent-run-casebook/
├── SKILL.md            # trigger conditions and workflow for agents
├── scripts/           # casebook.py (CLI) + normalize / redact / build / validate modules
├── references/         # input contracts, evidence model, API reference
├── assets/             # HTML template and CSS (inline, no JS)
├── tests/              # 316 unit tests + good/bad fixtures + canary manifest
├── examples/           # three synthetic runs for the demo
├── dsh-market/         # DSH market index
├── dsh-bundle/         # offline installable bundle (copy of the skill)
├── CHANGELOG.md
└── requirements.txt    # no required dependencies
```

## Security boundary

- Only processes the file you explicitly pass. No scanning of home directories, no reading live sessions, no publishing anywhere.
- Redaction is a hard gate, fail-closed: the residual scan runs twice (rule re-check on the final bytes, plus an independent shape detector); if either trips, nothing is written.
- The intermediate `run.raw.json` produced by the `normalize` sub-command is **not** redacted. Do not share it.
- `redaction-report.txt` contains the original sensitive snippets by design. Keep it local.
- Known limits are documented, not hidden: large real-world DSH exports are not stress-tested; the Claude Code log format is not a stable public contract; the Antigravity transcript format is undocumented and has not yet been validated against real sessions. Unknown fields are surfaced as warnings. Details in `references/`.

## Contributing and security reports

Bug reports, new input formats and docs fixes are welcome — see [CONTRIBUTING.md](CONTRIBUTING.md). Please never paste unredacted session logs into an issue: run the file through `scripts/make_canary.py` and attach the canary (structure only, every content string replaced) instead. Security issues: see [SECURITY.md](SECURITY.md) (GitHub private vulnerability reporting; no real name or email needed).

## License

MIT — see [LICENSE](LICENSE).
