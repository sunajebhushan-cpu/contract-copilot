# A&I Contract Co-pilot

Daily triage for TapTap Send Legal's **Ambassador / Influencer / Agency (A&I)
Scope-of-Work** contracts. It scans the *Ask Legal* Jira queue for new A&I tickets,
runs a **deterministic** review engine on each contract, and posts a summary to a
Slack channel. It runs as a Claude Code **cloud routine** — there is no server.

It is a co-pilot, not an approver: it never changes a Jira ticket. Noa makes every call.

## How a run works
1. `routine_main.py` queries Ask Legal for A&I tickets created in the last 24h.
2. It downloads each contract PDF and extracts the text (`fetchers.py`, `pypdf`).
3. `engine.py` produces a deterministic verdict — **FLAG / REVIEW / LIKELY_CLEAN /
   UNREADABLE**. There is **no LLM in the verdict path**.
4. It prints a Slack-ready digest between `<<<SLACK_MESSAGE>>>` markers; the routine's
   agent posts that text verbatim via the Slack connector (its only job is to relay).

## Files (everything here is required at runtime)
- `engine.py` — deterministic review: template detection, termination-clause diff vs.
  the canonical wording, data-privacy / entity / account-details checks, and structural
  anti-evasion hardening. Stdlib only.
- `fetchers.py` — Jira REST + PDF text extraction. Auth from env, https-pinned, strips
  the auth header on cross-host redirects (so the token never reaches a CDN host).
- `routine_main.py` — cloud entrypoint: scan → review → print the Slack digest.
- `contract_review_config.yaml` — Noa's rules + reply templates (human-editable).
- `data/templates/` — canonical Ambassador & Influencer/Agency templates the engine
  diffs against. **Real contracts contain PII and are git-ignored.**
- `tests/smoke_test.py` — PII-free smoke test of the engine.

## Environment (set on the routine — never committed)
- `JIRA_EMAIL`, `JIRA_TOKEN` — Atlassian API token (read access is enough).
- `JIRA_BASE` — optional; defaults to `https://taptapsend.atlassian.net`.

The routine needs outbound network access to the Jira host and its attachment CDN.

## Run locally
```bash
pip install -r requirements.txt
python3 tests/smoke_test.py                                  # engine smoke test
JIRA_EMAIL=you@taptapsend.com JIRA_TOKEN=*** python3 routine_main.py
```
