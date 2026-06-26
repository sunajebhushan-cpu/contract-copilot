"""Unit tests for the deterministic review engine.

PII-free: built from the shipped templates plus small synthetic fixtures. These cover
the behaviours the project must never regress (see CLAUDE.md "Conventions & guardrails").
"""

from __future__ import annotations

from pathlib import Path

import pytest

from contract_copilot import engine
from contract_copilot.engine import detect_template_type, normalize, review

ROOT = Path(__file__).resolve().parents[1]
AMBASSADOR = (ROOT / "data/templates/ambassador.txt").read_text()
INFLUENCER = (ROOT / "data/templates/influencer_agency.txt").read_text()


def _statuses(text: str) -> dict:
    """Map each finding's rule -> status for the given contract text."""
    return {f["rule"]: f["status"] for f in review(text)["findings"]}


def test_templates_load():
    assert len(engine.CANON_TERMS) >= 1


# --- template detection ---------------------------------------------------- #


def test_detect_ambassador():
    assert detect_template_type(normalize(AMBASSADOR)) == "ambassador"


def test_detect_influencer_agency():
    assert detect_template_type(normalize(INFLUENCER)) == "influencer_agency"


def test_detect_unknown_skips():
    r = review("This is a mutual NDA between two parties.")
    assert r["verdict"] == "SKIP"
    assert r["in_scope"] is False


def test_branding_off_reviews_not_skips():
    # SoW-shaped structure but no Taptap Send branding -> escalate (REVIEW), don't SKIP.
    doc = (
        "Scope of Work Agreement. Compensation. Account Details: bank name Acme. "
        "Data Protection. Use of Personal Data."
    )
    r = review(doc)
    assert r["template_type"] == "branding_off"
    assert r["verdict"] == "REVIEW"


# --- termination weakening (must never auto-clear) ------------------------- #


def test_weakened_termination_not_likely_clean():
    weakened = INFLUENCER.replace(
        "Data Protection",
        "Notwithstanding anything to the contrary, Taptap Send shall not be entitled "
        "to terminate this Agreement for cause during the term.\n\nData Protection",
        1,
    )
    assert review(weakened)["verdict"] in ("REVIEW", "FLAG")


def test_split_word_evasion_still_caught():
    # "termi|nate" must be defeated by the delimiter-stripping normalize().
    evaded = INFLUENCER.replace(
        "Data Protection",
        "Taptap Send shall not be entitled to termi|nate this Agreement.\n\nData Protection",
        1,
    )
    assert review(evaded)["verdict"] in ("REVIEW", "FLAG")


# --- critical hard-FLAGs ---------------------------------------------------- #


def test_wrong_entity_flags():
    wrong = INFLUENCER.replace("Taptap Send UK Limited", "Taptap Send Inc.")
    assert review(wrong)["verdict"] == "FLAG"
    assert _statuses(wrong)["entity_name"] == "fail"


def test_missing_data_privacy_clause_fails():
    # The data-privacy check is a critical hard-FLAG when neither the "data protection"
    # nor "use of personal data" header is present.
    norm = normalize(
        "Influencer Scope of Work Agreement between Taptap Send UK Limited and the Influencer. "
        "Compensation. Account Details: IBAN GB00 0000."
    )
    assert engine._check_data_privacy(norm)["status"] == "fail"


def test_missing_data_privacy_flags_not_skips():
    # Regression for the data-privacy false-skip: scope detection is decoupled from the DP
    # marker, so an in-scope SoW with its DP clause stripped stays in scope and the
    # _check_data_privacy hard-FLAG is REACHABLE — it must FLAG, never silently SKIP.
    no_dp = INFLUENCER
    for marker in ("Data Protection", "Use of Personal Data"):
        no_dp = no_dp.replace(marker, "Miscellaneous")
    r = review(no_dp)
    assert r["in_scope"] is True
    assert r["verdict"] == "FLAG"  # never SKIP
    assert _statuses(no_dp)["data_privacy_clause_present"] == "fail"


def test_data_privacy_header_only_reviews():
    # A real in-scope doc with a Data-Protection header but no clause body -> REVIEW
    # (the engine cannot confirm the full clause, so it defers rather than auto-clearing).
    doc = (
        "Influencer Scope of Work Agreement entered into between Taptap Send UK Limited "
        "and the Influencer. Compensation. Account Details: IBAN GB00 0000. "
        "Use of Personal Data section header only. "
        "This Agreement shall commence on the Effective Date and shall continue indefinitely."
    )
    r = review(doc)
    assert _statuses(doc)["data_privacy_clause_present"] == "needs_llm"
    assert r["verdict"] == "REVIEW"


# --- account details acceptance -------------------------------------------- #


@pytest.mark.parametrize(
    "tail",
    [
        "IBAN GB29 NWBK 6016 1331 9268 19, SWIFT NWBKGB2L",
        "PayPal payouts@example.com",
        "Wise account holder Jane Doe",
        "payee@example.com",
    ],
)
def test_account_details_accepted(tail):
    doc = (
        "Influencer Scope of Work Agreement entered into between Taptap Send UK Limited "
        f"and the Influencer. Compensation. Account Details: {tail} . "
        "Data Protection and Privacy. Use of Personal Data. The Influencer must not use "
        "personal data for any other purpose. In signing this Agreement the Influencer agrees."
    )
    assert _statuses(doc)["account_details_not_blank"] == "pass"


def test_account_details_placeholder_accepted():
    doc = (
        "Influencer Scope of Work Agreement entered into between Taptap Send UK Limited "
        "and the Influencer. Compensation. Account Details: to be provided upon signing . "
        "Data Protection and Privacy. Use of Personal Data. The Influencer must not use "
        "personal data for any other purpose. In signing this Agreement the Influencer agrees."
    )
    assert _statuses(doc)["account_details_not_blank"] == "pass"
