#!/usr/bin/env python3
"""
Contract Review Co-pilot — deterministic engine.

Scope: Ambassador & Influencer/Agency Scope-of-Work (SoW) agreements.

This module does the DETERMINISTIC work: normalize, high-confidence presence checks,
a focused diff of the termination clause vs. the canonical wording, and a whole-document
scan for termination-weakening language (so a carve-out hidden in any section is caught).
It surfaces "needs_llm" findings where judgment is required; the Claude routine adds the
LLM layer, which ALWAYS confirms the full diff before a note is allowed to say "clean".

Verdict ladder:
  FLAG          — unambiguous critical problem
  REVIEW        — needs LLM/Noa judgment
  LIKELY_CLEAN  — all deterministic checks pass (NOT a final "clean": the routine's LLM
                  still confirms the full document diff before the note says clean)
  SKIP          — not an in-scope A&I SoW (no note)
  UNREADABLE    — a contract was found but its text could not be extracted (escalate)

Canonical termination wording, entity, and signatory are anchored to the template files
in data/templates/ (which Noa owns). No third-party deps (stdlib only).
"""
from __future__ import annotations
import difflib
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TEMPLATE_FILES = {
    "ambassador": ROOT / "data/templates/ambassador.txt",
    "influencer_agency": ROOT / "data/templates/influencer_agency.txt",
}

ENTITY = "taptap send uk limited"
SIGNATORY = "charles edwards-kuhn"

ADDED_CLAUSE_MARKERS = [
    "exclusivity", "restricted activities", "confidentiality", "non-disclosure",
    "non disclosure", "indemnif", "intellectual property", "governing law",
    "non-compete", "non compete", "limitation of liability",
]

# Anchors marking the start of the term/termination clause (avoid "Payment Term").
TERM_ANCHORS = [
    "shall commence on the effective date", "commencing on the effective date",
    "effective date and shall continue", "initial term of this agreement",
    "open-ended term", "fixed term", "trial period followed",
]
TERM_PASS = 0.95   # >= this == essentially the canonical wording -> pass (clean samples ~1.0).
                   # ANY deviation below this -> REVIEW: the deterministic layer cannot tell a
                   # weakened termination clause from a valid bespoke term, so the LLM decides.

# Whole-document termination-weakening signals (caught regardless of section).
TERM_WEAKEN_PHRASES = [
    "not be entitled to terminate", "not entitled to terminate", "shall not terminate",
    "may not terminate", "cannot terminate", "no right to terminate", "may terminate only",
    "without the right to terminate", "waiver of termination", "right to end this agreement",
    "no right of cancellation", "cure period", "never for cause", "relinquish", "forgo",
    "surrender", "rescind", "rescission",
]


def normalize(text: str) -> str:
    t = text.lower()
    t = t.replace("’", "'").replace("“", '"').replace("”", '"')
    t = t.replace("–", "-").replace("—", "-")
    t = re.sub(r"&#10;|\\\[|\\\]|\\", " ", t)
    t = re.sub(r"[*_#>|]", "", t)   # DELETE table/markdown delimiters (so "termi|nate" -> "terminate",
                                    # defeating split-word evasion of the keyword checks)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def extract_term(norm: str) -> str:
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
    """True if the doc contains language that weakens termination rights — ANYWHERE,
    not just in the Term cell (defends against carve-outs hidden in other sections)."""
    if any(p in norm for p in TERM_WEAKEN_PHRASES):
        return True
    # a waiver near termination language
    for m in re.finditer(r"waiv", norm):
        if "terminat" in norm[max(0, m.start() - 70): m.start() + 70]:
            return True
    return False


def _load_canon_terms() -> list[str]:
    terms = []
    for fp in TEMPLATE_FILES.values():
        try:
            terms.append(extract_term(normalize(fp.read_text())))
        except OSError:
            pass
    return [t for t in terms if t]


CANON_TERMS = _load_canon_terms()


def _dp_to_closing(s: str) -> str | None:
    """The region from the Data-Protection header to the closing block — almost pure
    boilerplate in a legit contract, so an inserted clause here is easy to detect.
    URLs are stripped so an attacker can't pad the region back to template length."""
    dp, cl = s.find("data protection"), s.find("in signing this agreement")
    if dp == -1 or cl == -1 or cl <= dp:
        return None
    return re.sub(r"\s+", " ", re.sub(r"https?://\S+", " ", s[dp:cl])).strip()


_TEMPLATE_DP_REGION = {}
for _k, _fp in TEMPLATE_FILES.items():
    try:
        _TEMPLATE_DP_REGION[_k] = _dp_to_closing(normalize(_fp.read_text()))
    except OSError:
        pass

# A single inserted/changed block longer than this (chars) in the DP->closing region
# == a likely inserted clause -> REVIEW. Clean contracts' largest block is ~64; the
# demonstrated carve-out exploits insert >=96 (incl. padded + synonym variants).
EXTRA_CONTENT_MAX_INSERT = 90


def detect_template_type(norm: str) -> str:
    has_sow = "scope of work agreement" in norm
    has_tts = "taptap send" in norm
    structural = "compensation" in norm and ("data protection" in norm or "use of personal data" in norm)
    if not (has_sow and structural):
        return "unknown"
    if not has_tts:
        return "branding_off"  # SoW-shaped but TTS branding missing -> escalate, don't skip
    if "ambassador scope of work" in norm:
        return "ambassador"
    return "influencer_agency"


def _f(rule, severity, status, detail):
    return {"rule": rule, "severity": severity, "status": status, "detail": detail}


def review(contract_text: str) -> dict:
    norm = normalize(contract_text)

    if len(norm) < 40:
        return {"template_type": "unknown", "in_scope": False, "verdict": "UNREADABLE",
                "reasons": ["Contract text could not be read/extracted."], "minor_notes": [], "findings": []}

    ttype = detect_template_type(norm)
    if ttype == "unknown":
        return {"template_type": "unknown", "in_scope": False, "verdict": "SKIP",
                "reasons": ["Not an A&I SoW contract — skipped."], "minor_notes": [], "findings": []}
    if ttype == "branding_off":
        return {"template_type": "branding_off", "in_scope": True, "verdict": "REVIEW",
                "reasons": ["Looks like a SoW but the Taptap Send entity/branding wasn't found — please confirm."],
                "minor_notes": [], "findings": []}

    findings = []

    # CRITICAL: contracting entity
    findings.append(_f("entity_name", "critical", "pass" if ENTITY in norm else "fail",
                       "Entity is Taptap Send UK Limited" if ENTITY in norm
                       else "Contracting entity is NOT 'Taptap Send UK Limited'"))

    # CRITICAL: account details — scoped to the Account/Payment Details cell, not the whole doc
    acct_signals = ["account number", "account no", "account holder", "account name",
                    "iban", "swift", "sort code", "routing", "bank name"]
    # Non-bank payout methods Noa also accepts (confirmed on LEGAL-3614: PayPal is fine).
    ewallet_signals = ["paypal", "pay pal", "venmo", "zelle", "wise", "payoneer",
                       "revolut", "cash app", "cashapp", "skrill"]
    m = re.search(r"(?:account|payment) details\s*:?\s*(.{0,200})", norm)
    tail = m.group(1) if m else ""
    tail_has_signal = any(s in tail for s in acct_signals)
    # an e-wallet name OR an email address in the Account Details cell = a valid payout method
    tail_has_ewallet = (any(s in tail for s in ewallet_signals)
                        or bool(re.search(r"[\w.+-]+@[\w-]+\.[a-z]{2,}", tail)))
    placeholder = any(p in tail for p in ["to be provided", "communicated", "upon signing", "tbd", "to follow"])
    invoice_based = bool(re.search(r"payment method\s*:?\s*invoice", norm)) or "method invoice" in norm
    if tail_has_signal or tail_has_ewallet:
        findings.append(_f("account_details_not_blank", "critical", "pass",
                           "Account / payout details populated (bank or e-wallet/PayPal)"))
    elif placeholder or invoice_based:
        findings.append(_f("account_details_not_blank", "critical", "pass",
                           "Invoice-based / placeholder — bank details not required yet"))
    else:
        findings.append(_f("account_details_not_blank", "critical", "needs_llm",
                           "Could not confirm bank/account/payout details — check the Account Details row isn't blank."))

    # CRITICAL: data-privacy clause — require the clause BODY, not just a header + a stray link
    header = "data protection" in norm or "use of personal data" in norm
    body = ("must not use personal data" in norm or "solely for the purposes of fulfilling" in norm
            or "standard contractual clauses" in norm)
    if header and body:
        findings.append(_f("data_privacy_clause_present", "critical", "pass", "Data-privacy clause present"))
    elif header and not body:
        findings.append(_f("data_privacy_clause_present", "critical", "needs_llm",
                           "Data-Protection section present but the clause body wasn't detected — confirm it's the full clause."))
    else:
        findings.append(_f("data_privacy_clause_present", "critical", "fail", "Data-privacy clause MISSING"))

    # CRITICAL: termination wording vs canonical (focused diff)
    term_txt = extract_term(norm)
    term_sim = max((difflib.SequenceMatcher(None, term_txt, c).ratio() for c in CANON_TERMS), default=0.0)
    if not term_txt:
        findings.append(_f("term_wording", "critical", "needs_llm",
                           "Could not locate the Term clause — confirm it's present and unmodified."))
    elif term_sim >= TERM_PASS:
        findings.append(_f("term_wording", "critical", "pass", f"Term wording matches the template (sim {term_sim:.2f})"))
    else:
        findings.append(_f("term_wording", "critical", "needs_llm",
                           f"Term wording deviates from the template (sim {term_sim:.2f}) — confirm it isn't a "
                           f"modified termination clause / doesn't weaken termination-on-breach."))

    # CRITICAL: termination-weakening language anywhere in the document
    if termination_weakened(norm):
        findings.append(_f("termination_protection", "critical", "needs_llm",
                           "Language that may weaken termination rights detected (e.g. waiver / 'not entitled to "
                           "terminate') — confirm immediate-termination-on-breach is preserved."))

    # CRITICAL: extra content inserted after the Data-Protection clause (structural,
    # synonym-proof — catches a carve-out hidden in any wording, the false-clean exploit class).
    _region, _ref = _dp_to_closing(norm), _TEMPLATE_DP_REGION.get(ttype)
    if _region and _ref:
        _ops = difflib.SequenceMatcher(None, _ref, _region).get_opcodes()
        _max_insert = max((j2 - j1 for tag, i1, i2, j1, j2 in _ops if tag in ("insert", "replace")), default=0)
        if _max_insert > EXTRA_CONTENT_MAX_INSERT:
            findings.append(_f("extra_content_after_dp", "critical", "needs_llm",
                               f"A block of ~{_max_insert} chars after the Data-Protection clause isn't in the "
                               f"template — possible inserted clause; confirm nothing was added."))

    # CRITICAL (judgment): added clauses not in the template
    added = [k for k in ADDED_CLAUSE_MARKERS if k in norm]
    if added:
        findings.append(_f("added_clause", "critical", "needs_llm",
                           f"Possible non-template clause(s): {', '.join(added)} — confirm whether these are NEW "
                           f"obligations (flag) or benign references to the Terms (ok)."))

    # Umbrella (note only): the routine's LLM confirms the full diff before "clean".
    findings.append(_f("no_changes_outside_placeholders", "critical", "needs_llm",
                       "LLM to confirm nothing else changed outside the fillable placeholders."))

    # MINOR
    findings.append(_f("warning_line_removed", "minor", "pass" if "please make sure to" not in norm else "fail",
                       "Top template warning removed" if "please make sure to" not in norm
                       else "Template 'PLEASE MAKE SURE TO...' warning still present"))
    findings.append(_f("signatory_correct", "minor", "pass" if SIGNATORY in norm else "fail",
                       "Signatory is Charles Edwards-Kuhn" if SIGNATORY in norm
                       else "TTS signatory name is off (expected 'Charles Edwards-Kuhn')"))
    leftover = len(re.findall(r"\bn/a\b", norm)) >= 3 or "example:" in norm or "insert bank details" in norm
    findings.append(_f("leftover_template_language", "minor", "fail" if leftover else "pass",
                       "Leftover template/example rows (unfilled 'N/A' rows or example text) — suggest removing"
                       if leftover else "No leftover template/example rows"))

    crit_fail = [f for f in findings if f["severity"] == "critical" and f["status"] == "fail"]
    crit_llm = [f for f in findings if f["severity"] == "critical" and f["status"] == "needs_llm"
                and f["rule"] != "no_changes_outside_placeholders"]
    minor_fail = [f for f in findings if f["severity"] == "minor" and f["status"] == "fail"]

    if crit_fail:
        verdict = "FLAG"
    elif crit_llm:
        verdict = "REVIEW"
    else:
        verdict = "LIKELY_CLEAN"
    reasons = [f["detail"] for f in (crit_fail + crit_llm + minor_fail)]
    return {"template_type": ttype, "in_scope": True, "verdict": verdict,
            "reasons": reasons, "minor_notes": [f["detail"] for f in minor_fail], "findings": findings}


def _main():
    import sys
    files = [Path(p) for p in sys.argv[1:]] or sorted((ROOT / "data/contracts").glob("*.txt"))
    for fp in files:
        r = review(fp.read_text())
        print(f"{fp.name[:52]:<54} -> [{r['verdict']}] ({r['template_type']})")
        for f in r["findings"]:
            if f["status"] != "pass":
                print(f"      [{'✗' if f['status']=='fail' else '?'}] {f['rule']}: {f['detail']}")


if __name__ == "__main__":
    _main()
