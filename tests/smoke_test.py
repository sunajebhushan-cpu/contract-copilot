#!/usr/bin/env python3
"""PII-free smoke test for the deterministic engine.

Uses only the shipped (non-PII) templates, plus a synthetic weakened variant, to verify
the engine loads and behaves on the cases that matter most. Real contracts are
git-ignored, so this is what travels with the repo / runs in CI.

Runs two ways:
    python3 tests/smoke_test.py     # standalone script — exit 0 = all pass
    pytest tests/smoke_test.py      # collected as test_smoke()
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from contract_copilot import engine  # noqa: E402
from contract_copilot.engine import review  # noqa: E402

TEMPLATE = ROOT / "data/templates/influencer_agency.txt"


def _checks() -> list:
    """Return a list of (name, ok) smoke checks."""
    results = []

    def check(name: str, cond: bool) -> None:
        results.append((name, bool(cond)))

    # 1) Canonical term wording loaded from the shipped templates.
    check("templates load (CANON_TERMS present)", len(engine.CANON_TERMS) >= 1)

    # 2) A non-contract document is skipped (not flagged, not reviewed).
    check(
        "non-contract -> SKIP",
        review("This is a mutual NDA between two parties.")["verdict"] == "SKIP",
    )

    tmpl = TEMPLATE.read_text()

    # 3) The pristine template is recognised as an in-scope A&I SoW.
    check("pristine template -> in_scope", review(tmpl)["in_scope"] is True)

    # 4) A termination carve-out (anywhere) is NEVER auto-cleared.
    weakened = tmpl.replace(
        "Data Protection",
        "Notwithstanding anything to the contrary, Taptap Send shall not be entitled "
        "to terminate this Agreement for cause during the term.\n\nData Protection",
        1,
    )
    check(
        "weakened termination -> not LIKELY_CLEAN",
        review(weakened)["verdict"] in ("REVIEW", "FLAG"),
    )

    # 5) Wrong contracting entity is caught.
    wrong_entity = tmpl.replace("Taptap Send UK Limited", "Taptap Send Inc.")
    check("wrong entity -> FLAG", review(wrong_entity)["verdict"] == "FLAG")

    # 6) PayPal / e-wallet payout counts as valid account details (Noa feedback, LEGAL-3614).
    paypal_doc = (
        "Influencer Scope of Work Agreement. This Influencer Scope of Work Agreement is entered "
        "into between Taptap Send UK Limited and the Influencer. Compensation. "
        "Account Details: PayPal payouts@example.com . "
        "Data Protection and Privacy. Use of Personal Data. The Influencer must not use personal "
        "data for any other purpose. In signing this Agreement the Influencer agrees."
    )
    acct = {f["rule"]: f["status"] for f in review(paypal_doc)["findings"]}.get(
        "account_details_not_blank"
    )
    check("PayPal payout accepted as account details", acct == "pass")

    # 7) "Ltd" is accepted as equivalent to "Limited" in the contracting entity (LEGAL-3538).
    ltd_doc = paypal_doc.replace("Taptap Send UK Limited", "Taptap Send UK Ltd")
    ltd_entity = {f["rule"]: f["status"] for f in review(ltd_doc)["findings"]}.get("entity_name")
    check("'Ltd' accepted as Taptap Send UK Limited", ltd_entity == "pass")
    check("'Ltd' entity does not hard-FLAG", review(ltd_doc)["verdict"] != "FLAG")

    # 8) A wallet + phone payout (e.g. Whish Wallet) counts as populated account details (LEGAL-3658).
    whish_doc = paypal_doc.replace("PayPal payouts@example.com", "Whish Wallet +961 78 147 5742")
    whish_acct = {f["rule"]: f["status"] for f in review(whish_doc)["findings"]}.get(
        "account_details_not_blank"
    )
    check("Whish Wallet + phone accepted as account details", whish_acct == "pass")

    return results


def test_smoke() -> None:
    """Pytest entry point: every smoke check must pass."""
    failures = [name for name, ok in _checks() if not ok]
    assert not failures, f"smoke checks failed: {failures}"


def main() -> int:
    results = _checks()
    print("Engine smoke test")
    print("-" * 48)
    for name, ok in results:
        print(f"  [{'PASS' if ok else 'FAIL'}] {name}")
    passed = sum(1 for _, ok in results if ok)
    print("-" * 48)
    print(f"{passed}/{len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
