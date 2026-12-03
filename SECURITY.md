# Security Policy

Agent Run Casebook's whole premise is that the files it produces are safe to share. A security bug is anything that breaks that promise.

## Supported versions

Only the latest minor release receives fixes. If you find an issue on an older version, please re-test on the latest `main` or Release before reporting.

| Version            | Supported |
|--------------------|-----------|
| latest `main` / Release | ✅ |
| older versions    | ❌ |

## Reporting a vulnerability

Use GitHub's **private vulnerability reporting**: Security tab → **Report a vulnerability**. It does not require your real name or a public issue. Please do not open a public issue for security problems.

Response target: acknowledgement within 72 hours, a fix or a documented decision within 14 days. This is a solo-maintained project; if it takes longer, the report will say so.

When reporting, include if possible: the input shape that triggers it (see "Sending a sample" below), the command you ran, the exit code, and which output file leaked what kind of data (rule ID or a description of the data type — **not** the secret itself).

## What counts as a security issue

In scope:

- **Redaction bypass** — keys, tokens, cookies, connection strings, private keys, credentials or PII surviving into the shareable products (`casebook.html`, `casebook.md`, `run.json`), or the fail-closed gate being skipped.
- **Injection** — any way to get script execution or external requests out of `casebook.html` (which is supposed to be static, JS-free and CSP-locked).
- **Zip bomb / resource exhaustion** — a crafted ZIP or compressed session that makes the tool consume unbounded memory or disk.
- **Unexpected file writes** — products or intermediate files written outside `--out`, or partial products left behind after the hard gate trips.

Out of scope (by design, documented):

- `redaction-report.txt` contains the original sensitive snippets — it is the audit trail and must stay local.
- `run.raw.json` from the `normalize` sub-command is unredacted by design.
- Natural-language entities (names, company names, codenames) are not auto-redacted; use `--denylist`.
- Content the agent under review generated.

## Sending a sample

Never attach an unredacted session log. Run it through the shape-preserving canary tool first — it keeps the record structure (which is what we need to reproduce) and replaces every content string:

```bash
python scripts/make_canary.py your-session.jsonl --out canary.jsonl
```

Attach the canary, not the original. The tool reads only the file you pass, is deterministic, and writes nothing unless every string in its output is a placeholder or a known enum value and the project's residual scan comes back clean. Keys and enum-like values are kept by design, so glance over the file once before attaching it.
