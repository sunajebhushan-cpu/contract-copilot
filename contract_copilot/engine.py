#!/usr/bin/env python3
"""Contract Review Co-pilot — deterministic review engine.

Scope: Ambassador & Influencer/Agency Scope-of-Work (SoW) agreements.

This module does the DETERMINISTIC work: normalize, high-confidence presence checks,
a focused diff of the termination clause vs. the canonical wording, and a whole-document
scan for termination-weakening language (so a carve-out hidden in any section is caught).
It surfaces ``needs_llm`` findings where judgment is required; the Claude routine adds the
LLM layer, which ALWAYS confirms the full diff before a note is allowed to say "clean".

Verdict ladder:
  FLAG          — unambiguous critical problem
  REVIEW        — needs LLM/Noa judgment
  LIKELY_CLEAN  — all deterministic checks pass (NOT a final "clean": the routine's LLM
                  still confirms the full document diff before the note says clean)
  SKIP          — not an in-scope A&I SoW (no note)
  UNREADABLE    — a contract was found but its text could not be extracted (escalate)

Canonical termination wording, entity, and signatory are anchored to the template files
in ``data/templates/`` (which Legal owns). No third-party deps (stdlib only).

The engine is intentionally conservative: any deviation it cannot prove benign defers to
a human via ``REVIEW`` rather than auto-clearing. Only the two unambiguous critical checks
(wrong contracting entity, missing data-privacy clause) ever hard-FLAG.
"""
from __future__ import annotations

import difflib
import itertools
import re
import sys
from pathlib import Path

# data/templates lives at the repo root, one level above this package.
ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_FILES = {
    "ambassador": ROOT / "data/templates/ambassador.txt",
    "influencer_agency": ROOT / "data/templates/influencer_agency.txt",
}

ENTITY = "taptap send uk limited"
SIGNATORY = "charles edwards-kuhn"

ADDED_CLAUSE_MARKERS = [
    "exclusivity",
    "restricted activities",
    "confidentiality",
    "non-disclosure",
    "non disclosure",
    "indemnif",
    "intellectual property",
    "governing law",
    "non-compete",
    "non compete",
    "limitation of liability",
]

# Anchors marking the start of the term/termination clause (avoid "Payment Term").
TERM_ANCHORS = [
    "shall commence on the effective date",
    "commencing on the effective date",
    "effective date and shall continue",
    "initial term of this agreement",
    "open-ended term",
    "fixed term",
    "trial period followed",
]

# >= this == essentially the canonical wording -> pass (clean samples ~1.0).
# ANY deviation below this -> REVIEW: the deterministic layer cannot tell a weakened
# termination clause from a valid bespoke term, so the LLM decides.
TERM_PASS = 0.95

# Whole-document termination-weakening signals (caught regardless of section).
TERM_WEAKEN_PHRASES = [
    "not be entitled to terminate",
    "not entitled to terminate",
    "shall not terminate",
    "may not terminate",
    "cannot terminate",
    "no right to terminate",
    "may terminate only",
    "without the right to terminate",
    "waiver of termination",
    "right to end this agreement",
    "no right of cancellation",
    "cure period",
    "never for cause",
    "relinquish",
    "forgo",
    "surrender",
    "rescind",
    "rescission",
]

# A single inserted/changed block longer than this (chars) in the DP->closing region
# == a likely inserted clause -> REVIEW. Clean contracts' largest block is ~64; the
# demonstrated carve-out exploits insert >=96 (incl. padded + synonym variants).
EXTRA_CONTENT_MAX_INSERT = 90

# Non-bank account-detail signals.
ACCOUNT_SIGNALS = [
    "account number",
    "account no",
    "account holder",
    "account name",
    "iban",
    "swift",
    "sort code",
    "routing",
    "bank name",
]
# Non-bank payout methods Legal also accepts (confirmed on LEGAL-3614: PayPal is fine;
# LEGAL-3658: a Whish Wallet + phone number is fine). Includes the wallets / mobile-money
# services common in TTS corridors.
EWALLET_SIGNALS = [
    "paypal",
    "pay pal",
    "venmo",
    "zelle",
    "wise",
    "payoneer",
    "revolut",
    "cash app",
    "cashapp",
    "skrill",
    "whish",
    "wallet",
    "mobile money",
    "mpesa",
    "m-pesa",
    "momo",
    "wave",
]

# A review result: {template_type, in_scope, verdict, reasons, minor_notes, findings}.
Finding = dict[str, str]
ReviewResult = dict[str, object]


def normalize(text: str) -> str:
    """Lower-case and strip markdown/table delimiters so split-word evasion fails.

    Deleting ``[*_#>|]`` means an attacker cannot dodge a keyword check by writing it
    as ``termi|nate`` or ``**termin**ate``; after normalization both read ``terminate``.
    """
    t = text.lower()
    t = t.replace("’", "'").replace("“", '"').replace("”", '"')
    t = t.replace("–", "-").replace("—", "-")
    t = re.sub(r"&#10;|\\\[|\\\]|\\", " ", t)
    t = re.sub(r"[*_#>|]", "", t)  # DELETE table/markdown delimiters
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def extract_term(norm: str) -> str:
    """Return the Term/termination clause region from normalized text (``""`` if absent)."""
    starts = [norm.find(a) for a in TERM_ANCHORS]
    starts = [i for i in starts if i != -1]
    if not starts:
        return ""
    start = min(starts)
    end = norm.find("data protection", start)
    if end == -1:
        end = min(start + 600, len(norm))
    return norm[start:end].strip()


def termination_weakened(norm: str) -> bool:
    """True if the doc weakens termination rights ANYWHERE, not just in the Term cell.

    Defends against carve-outs hidden in other sections by scanning the whole document
    for known weakening phrases plus any "waiv*" within 70 chars of "terminat*".
    """
    if any(p in norm for p in TERM_WEAKEN_PHRASES):
        return True
    for m in re.finditer(r"waiv", norm):
        if "terminat" in norm[max(0, m.start() - 70) : m.start() + 70]:
            return True
    return False


def _load_canon_terms() -> list[str]:
    """Extract the canonical Term clause from every shipped template."""
    terms = []
    for fp in TEMPLATE_FILES.values():
        try:
            terms.append(extract_term(normalize(fp.read_text())))
        except OSError:
            pass
    return [t for t in terms if t]


# The standard influencer/agency Term table offers three selectable options (Trial period,
# Fixed term, Open-ended term). A contract may legitimately keep ANY subset — in practice most
# keep all three, and Legal approves them (verified LEGAL-3762/3757/3658/3619). Each option
# defers termination to "the termination provisions in the Terms" (the standard mechanism).
# We register EVERY combination of the standard options as canonical, so a standard multi-option
# table matches ~1.0 instead of scoring ~0.55 against a single-option template (the mass
# false-positive we saw). A genuine modification (inserted carve-out / altered mechanism, e.g.
# LEGAL-3500/3534 at sim ~0.37) still matches none of these and defers to REVIEW.
_STD_TERM_OPTIONS = [
    normalize(
        'Trial Period followed by indefinite term. The initial term of this Agreement shall be '
        'for a trial period of 1 month ("Trial Period"), commencing on the Effective Date. If, in '
        'accordance with Section 2.3 of the Terms, the parties decide to continue with the '
        'Agreement at the end of the trial period, the term of the Agreement shall become '
        'indefinite until terminated in accordance with the termination provisions in the Terms.'
    ),
    normalize(
        'Fixed Term. Unless terminated earlier in accordance with the termination clauses in this '
        'Agreement, this Agreement shall commence on the Effective Date and shall continue for a '
        'period of six months, where it shall automatically terminate without notice unless '
        'otherwise agreed between the parties in writing or terminated earlier in accordance with '
        'the termination provisions in the Terms.'
    ),
    normalize(
        'Open-ended term until terminated by notice. This Agreement shall commence on the '
        'Effective Date and shall continue indefinitely until terminated by either party in '
        'accordance with the termination provisions in the Terms.'
    ),
]

# All non-empty combinations of the standard options (order preserved), joined as they appear.
_STD_TERM_VARIANTS = [
    " ".join(combo)
    for r in range(1, len(_STD_TERM_OPTIONS) + 1)
    for combo in itertools.combinations(_STD_TERM_OPTIONS, r)
]

CANON_TERMS = _load_canon_terms() + _STD_TERM_VARIANTS


def _dp_to_closing(s: str) -> str | None:
    """Return the Data-Protection-header → closing-block region of normalized text.

    This region is almost pure boilerplate in a legit contract, so an inserted clause
    here is easy to detect structurally. URLs are stripped so an attacker can't pad the
    region back to template length. Returns ``None`` if the region can't be delimited.
    """
    dp, cl = s.find("data protection"), s.find("in signing this agreement")
    if dp == -1 or cl == -1 or cl <= dp:
        return None
    return re.sub(r"\s+", " ", re.sub(r"https?://\S+", " ", s[dp:cl])).strip()


def _load_template_dp_regions() -> dict[str, str | None]:
    """Pre-compute the DP→closing reference region for each template."""
    regions: dict[str, str | None] = {}
    for key, fp in TEMPLATE_FILES.items():
        try:
            regions[key] = _dp_to_closing(normalize(fp.read_text()))
        except OSError:
            pass
    return regions


_TEMPLATE_DP_REGION = _load_template_dp_regions()


def detect_template_type(norm: str) -> str:
    """Classify normalized text as ambassador / influencer_agency / branding_off / unknown.

    The in-scope gate is the SoW title + the Compensation section. It deliberately does
    NOT require a data-protection marker: a contract that has had its DP clause stripped
    is still an in-scope A&I SoW and MUST reach the engine so ``_check_data_privacy`` can
    hard-FLAG the missing clause. Gating scope on the DP marker would silently SKIP (and
    drop) exactly the dangerous case the DP check exists to catch.
    """
    has_sow = "scope of work agreement" in norm
    has_tts = "taptap send" in norm
    # SoW-shaped: the title plus the Compensation section. DP marker is NOT part of scope.
    structural = "compensation" in norm
    if not (has_sow and structural):
        return "unknown"
    if not has_tts:
        return "branding_off"  # SoW-shaped but TTS branding missing -> escalate, don't skip
    if "ambassador scope of work" in norm:
        return "ambassador"
    return "influencer_agency"


def _f(rule: str, severity: str, status: str, detail: str) -> Finding:
    """Build a single finding record."""
    return {"rule": rule, "severity": severity, "status": status, "detail": detail}


def _check_entity(norm: str) -> Finding:
    """CRITICAL: the contracting entity must be 'Taptap Send UK Limited' (or 'Ltd')."""
    # "Ltd" is the standard abbreviation of "Limited"; Legal treats them as equivalent
    # (LEGAL-3538 "Taptap Send UK Ltd" was approved). The trailing \b stops "ltd" matching
    # "ltda" (a different, foreign company suffix). Wrong entities (e.g. "...Inc.") still fail.
    if re.search(r"taptap send uk (?:limited|ltd)\b", norm):
        return _f("entity_name", "critical", "pass", "Entity is Taptap Send UK Limited")
    return _f(
        "entity_name", "critical", "fail", "Contracting entity is NOT 'Taptap Send UK Limited'"
    )


def _check_account_details(norm: str) -> Finding:
    """CRITICAL: the Account/Payment Details cell must be populated (or a placeholder).

    Accepts bank details, an e-wallet/PayPal/email payout, or an explicit
    placeholder/invoice-based arrangement (Legal confirmed PayPal is acceptable).
    """
    m = re.search(r"(?:account|payment) details\s*:?\s*(.{0,200})", norm)
    tail = m.group(1) if m else ""
    tail_has_signal = any(s in tail for s in ACCOUNT_SIGNALS)
    # an e-wallet/wallet name, an email, OR a phone/mobile-money number in the Account Details
    # cell = a populated payout method (the rule only requires the cell isn't blank).
    tail_has_ewallet = (
        any(s in tail for s in EWALLET_SIGNALS)
        or bool(re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", tail))  # email payout
        or bool(re.search(r"\+?\d[\d\s()\-]{6,}\d", tail))  # phone / mobile-money number
    )
    placeholder = any(
        p in tail for p in ["to be provided", "communicated", "upon signing", "tbd", "to follow"]
    )
    invoice_based = (
        bool(re.search(r"payment method\s*:?\s*invoice", norm)) or "method invoice" in norm
    )
    if tail_has_signal or tail_has_ewallet:
        return _f(
            "account_details_not_blank",
            "critical",
            "pass",
            "Account / payout details populated (bank, e-wallet/PayPal, or wallet/phone payout)",
        )
    if placeholder or invoice_based:
        return _f(
            "account_details_not_blank",
            "critical",
            "pass",
            "Invoice-based / placeholder — bank details not required yet",
        )
    return _f(
        "account_details_not_blank",
        "critical",
        "needs_llm",
        "Could not confirm bank/account/payout details — check the Account Details row isn't blank.",
    )


def _check_data_privacy(norm: str) -> Finding:
    """CRITICAL: a data-privacy clause body must be present, not just a header + stray link."""
    header = "data protection" in norm or "use of personal data" in norm
    body = (
        "must not use personal data" in norm
        or "solely for the purposes of fulfilling" in norm
        or "standard contractual clauses" in norm
    )
    if header and body:
        return _f("data_privacy_clause_present", "critical", "pass", "Data-privacy clause present")
    if header and not body:
        return _f(
            "data_privacy_clause_present",
            "critical",
            "needs_llm",
            "Data-Protection section present but the clause body wasn't detected — "
            "confirm it's the full clause.",
        )
    return _f("data_privacy_clause_present", "critical", "fail", "Data-privacy clause MISSING")


def _check_term_wording(norm: str) -> Finding:
    """CRITICAL: Term wording vs. canonical (focused diff); deviations defer to REVIEW."""
    term_txt = extract_term(norm)
    term_sim = max(
        (difflib.SequenceMatcher(None, term_txt, c).ratio() for c in CANON_TERMS), default=0.0
    )
    if not term_txt:
        return _f(
            "term_wording",
            "critical",
            "needs_llm",
            "Could not locate the Term clause — confirm it's present and unmodified.",
        )
    if term_sim >= TERM_PASS:
        return _f(
            "term_wording",
            "critical",
            "pass",
            f"Term wording matches the template (sim {term_sim:.2f})",
        )
    return _f(
        "term_wording",
        "critical",
        "needs_llm",
        f"Term wording deviates from the template (sim {term_sim:.2f}) — confirm it isn't a "
        f"modified termination clause / doesn't weaken termination-on-breach.",
    )


def _check_extra_content_after_dp(norm: str, ttype: str) -> Finding | None:
    """CRITICAL: catch a clause inserted after the Data-Protection clause (structural).

    Synonym-proof: structurally diffs the DP→closing region against the template, so an
    inserted carve-out is caught regardless of its wording. Returns ``None`` if nothing
    suspicious (or the region can't be delimited).
    """
    region, ref = _dp_to_closing(norm), _TEMPLATE_DP_REGION.get(ttype)
    if not (region and ref):
        return None
    ops = difflib.SequenceMatcher(None, ref, region).get_opcodes()
    max_insert = max(
        (j2 - j1 for tag, _i1, _i2, j1, j2 in ops if tag in ("insert", "replace")), default=0
    )
    if max_insert > EXTRA_CONTENT_MAX_INSERT:
        return _f(
            "extra_content_after_dp",
            "critical",
            "needs_llm",
            f"A block of ~{max_insert} chars after the Data-Protection clause isn't in the "
            f"template — possible inserted clause; confirm nothing was added.",
        )
    return None


def _minor_findings(norm: str) -> list[Finding]:
    """The minor (note-only) checks: top warning, signatory, leftover template language."""
    findings = []
    findings.append(
        _f(
            "warning_line_removed",
            "minor",
            "pass" if "please make sure to" not in norm else "fail",
            (
                "Top template warning removed"
                if "please make sure to" not in norm
                else "Template 'PLEASE MAKE SURE TO...' warning still present"
            ),
        )
    )
    findings.append(
        _f(
            "signatory_correct",
            "minor",
            "pass" if SIGNATORY in norm else "fail",
            (
                "Signatory is Charles Edwards-Kuhn"
                if SIGNATORY in norm
                else "TTS signatory name is off (expected 'Charles Edwards-Kuhn')"
            ),
        )
    )
    leftover = (
        len(re.findall(r"\bn/a\b", norm)) >= 3
        or "example:" in norm
        or "insert bank details" in norm
    )
    findings.append(
        _f(
            "leftover_template_language",
            "minor",
            "fail" if leftover else "pass",
            (
                "Leftover template/example rows (unfilled 'N/A' rows or example text) — suggest removing"
                if leftover
                else "No leftover template/example rows"
            ),
        )
    )
    return findings


def review(contract_text: str) -> ReviewResult:
    """Run the full deterministic review on a contract's raw text.

    Returns a dict with ``template_type``, ``in_scope``, ``verdict``, ``reasons``,
    ``minor_notes`` and ``findings``. See module docstring for the verdict ladder.
    """
    norm = normalize(contract_text)

    if len(norm) < 40:
        return {
            "template_type": "unknown",
            "in_scope": False,
            "verdict": "UNREADABLE",
            "reasons": ["Contract text could not be read/extracted."],
            "minor_notes": [],
            "findings": [],
        }

    ttype = detect_template_type(norm)
    if ttype == "unknown":
        return {
            "template_type": "unknown",
            "in_scope": False,
            "verdict": "SKIP",
            "reasons": ["Not an A&I SoW contract — skipped."],
            "minor_notes": [],
            "findings": [],
        }
    if ttype == "branding_off":
        return {
            "template_type": "branding_off",
            "in_scope": True,
            "verdict": "REVIEW",
            "reasons": [
                "Looks like a SoW but the Taptap Send entity/branding wasn't found — "
                "please confirm."
            ],
            "minor_notes": [],
            "findings": [],
        }

    findings: list[Finding] = [
        _check_entity(norm),
        _check_account_details(norm),
        _check_data_privacy(norm),
        _check_term_wording(norm),
    ]

    # CRITICAL: termination-weakening language anywhere in the document.
    if termination_weakened(norm):
        findings.append(
            _f(
                "termination_protection",
                "critical",
                "needs_llm",
                "Language that may weaken termination rights detected (e.g. waiver / "
                "'not entitled to terminate') — confirm immediate-termination-on-breach "
                "is preserved.",
            )
        )

    # CRITICAL: extra content inserted after the Data-Protection clause (structural).
    extra = _check_extra_content_after_dp(norm, ttype)
    if extra is not None:
        findings.append(extra)

    # CRITICAL (judgment): added clauses not in the template.
    added = [k for k in ADDED_CLAUSE_MARKERS if k in norm]
    if added:
        findings.append(
            _f(
                "added_clause",
                "critical",
                "needs_llm",
                f"Possible non-template clause(s): {', '.join(added)} — confirm whether "
                f"these are NEW obligations (flag) or benign references to the Terms (ok).",
            )
        )

    # Umbrella (note only): the routine's LLM confirms the full diff before "clean".
    findings.append(
        _f(
            "no_changes_outside_placeholders",
            "critical",
            "needs_llm",
            "LLM to confirm nothing else changed outside the fillable placeholders.",
        )
    )

    findings.extend(_minor_findings(norm))

    crit_fail = [f for f in findings if f["severity"] == "critical" and f["status"] == "fail"]
    crit_llm = [
        f
        for f in findings
        if f["severity"] == "critical"
        and f["status"] == "needs_llm"
        and f["rule"] != "no_changes_outside_placeholders"
    ]
    minor_fail = [f for f in findings if f["severity"] == "minor" and f["status"] == "fail"]

    if crit_fail:
        verdict = "FLAG"
    elif crit_llm:
        verdict = "REVIEW"
    else:
        verdict = "LIKELY_CLEAN"
    reasons = [f["detail"] for f in (crit_fail + crit_llm + minor_fail)]
    return {
        "template_type": ttype,
        "in_scope": True,
        "verdict": verdict,
        "reasons": reasons,
        "minor_notes": [f["detail"] for f in minor_fail],
        "findings": findings,
    }


def _main(argv: list[str]) -> int:
    """CLI: review the given text files (or the local corpus) and print non-pass findings."""
    files = [Path(p) for p in argv] or sorted((ROOT / "data/contracts").glob("*.txt"))
    for fp in files:
        r = review(fp.read_text())
        print(f"{fp.name[:52]:<54} -> [{r['verdict']}] ({r['template_type']})")
        for f in r["findings"]:  # type: ignore[union-attr]
            if f["status"] != "pass":
                marker = "✗" if f["status"] == "fail" else "?"
                print(f"      [{marker}] {f['rule']}: {f['detail']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
