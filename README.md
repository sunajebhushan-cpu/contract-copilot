# A&I Contract Co-pilot

Daily triage for TapTap Send Legal's **Ambassador / Influencer / Agency (A&I)
Scope-of-Work** contracts. It scans the *Ask Legal* Jira queue for new A&I tickets,
runs a **deterministic** review engine on each contract, and posts a summary to a
Slack channel. It runs as a Claude Code **cloud routine** — there is no server.

It is a co-pilot, not an approver. Verdicts come from deterministic code, never an LLM,
and Legal makes every call. By default it only *reads* Jira and prints a Slack digest;
the optional Jira write-back (below) is OFF unless explicitly enabled.

## How a run works
1. `routine_main.py` queries Ask Legal for A&I tickets created in the last 24h.
2. It downloads each contract PDF and extracts the text (pypdf).
3. The engine produces a deterministic verdict — **FLAG / REVIEW / LIKELY_CLEAN /
   UNREADABLE** (or **SKIP** for out-of-scope docs). There is **no LLM in the verdict path**.
4. It prints a Slack-ready digest between `<<<SLACK_MESSAGE>>>` markers; the routine's
   agent posts that text verbatim via the Slack connector (its only job is to relay).
5. *(Optional)* If `COPILOT_WRITE_JIRA=1`, it also posts an idempotent internal note per
   ticket — see "Jira write-back" below.

## Layout
```
contract_copilot/          # the package (all logic lives here)
  engine.py                # deterministic review (stdlib-only): template detection,
                           #   termination-clause diff, entity / data-privacy / account
                           #   checks, structural anti-evasion hardening
  jira_client.py           # Jira REST: auth (env), https-pinned, cross-host auth-strip,
                           #   timeouts + retry/backoff, attachment text, ticket search,
                           #   idempotent internal-note write-back + ADF helper
  review.py                # scan orchestration: review each ticket, optional write-back
  slackfmt.py              # Slack digest + Jira-note formatting + failure alert
  config.py                # env-driven config (Jira creds/base, feature flags, HTTP knobs)
routine_main.py            # cloud entrypoint (thin): scan -> print Slack digest
review_text.py             # Drive-link path (thin): run engine on one text file -> JSON
engine.py / fetchers.py    # backwards-compatible top-level shims for the historical CLIs
data/templates/            # canonical Ambassador & Influencer/Agency templates the engine
                           #   diffs against (required at runtime). Real contracts contain
                           #   PII and are git-ignored — only templates ship.
contract_review_config.yaml  # Legal's human-readable rules + reply templates
tests/                     # pytest suite + the PII-free smoke test
```

## Environment (set on the routine — never committed)
- `JIRA_EMAIL`, `JIRA_TOKEN` — Atlassian API token (read access is enough for the scan;
  the write-back needs comment permission).
- `JIRA_BASE` — optional; defaults to `https://taptapsend.atlassian.net`.
- `COPILOT_WRITE_JIRA=1` — enable the per-ticket internal-note write-back (default OFF).
- `COPILOT_DRY_RUN=1` — with write-back enabled, log the note that *would* be posted
  instead of posting it.

The routine needs outbound network access to the Jira host and its attachment CDN.

## Jira write-back (optional, OFF by default)
When `COPILOT_WRITE_JIRA=1`, after building the Slack digest the routine posts one
**internal** (agent-only) Jira note per ticket via the JSM comment API
(`POST /rest/api/3/issue/{key}/comment`), with the body rendered as ADF and the
`sd.public.comment = {"internal": true}` property so it stays internal.

It is **idempotent**: before posting, it GETs the ticket's comments and skips if a prior
Co-pilot note already exists (detected by a leading `🤖 Contract Co-pilot` header line).
A write-back failure on one ticket is logged and never aborts the scan or the digest.
Use `COPILOT_DRY_RUN=1` to preview notes without writing anything.

## Run locally
```bash
pip install -r requirements.txt                # runtime only (pypdf)
pip install -e ".[dev]"                         # + pytest / ruff / black for development

python3 tests/smoke_test.py                     # PII-free engine smoke test (exit 0 = pass)
python3 -m pytest                               # full unit suite (HTTP fully mocked)

JIRA_EMAIL=you@taptapsend.com JIRA_TOKEN=*** python3 routine_main.py   # scan -> Slack digest
python3 review_text.py <contract.txt>           # Drive-link path: engine verdict as JSON
```
```bash
ruff check .        # lint
black .             # format
```
