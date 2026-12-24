from datetime import UTC, datetime

import pytest
from relaypay.risk_review.checks import (
    HARD_STOP_CLASSIFICATIONS,
    claims_risk,
    deterministic_checks,
    escalation_reason,
    is_hard_stop,
    names_consistent,
    review_escalation_reason,
    severity_band,
)

NOW = datetime(2026, 9, 25, tzinfo=UTC)


def _snapshot(kind: str) -> dict[str, object]:
    from apps.merchant_site.main import _snapshot

    return _snapshot(kind)  # type: ignore[arg-type]


def test_clean_site_scores_zero_risk_with_low_severity() -> None:
    checks, breakdown = deterministic_checks(_snapshot("COMPLETE_CLEAN"), now=NOW)
    assert breakdown.total == 0
    assert severity_band(breakdown.total) == "LOW"
    assert not any(is_hard_stop(item.classification) for item in checks)


def test_deterministic_scores_are_reproducible_across_runs() -> None:
    for kind in (
        "COMPLETE_CLEAN",
        "MISSING_POLICIES",
        "YOUNG_DOMAIN",
        "PRICE_OUTLIER",
        "SUSPICIOUS_CLAIMS",
        "PROHIBITED_CATEGORY",
    ):
        first_checks, first = deterministic_checks(_snapshot(kind), now=NOW)
        second_checks, second = deterministic_checks(_snapshot(kind), now=NOW)
        assert first == second
        assert [item.classification for item in first_checks] == [
            item.classification for item in second_checks
        ]


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        (0, "LOW"),
        (29, "LOW"),
        (30, "MEDIUM"),
        (59, "MEDIUM"),
        (60, "HIGH"),
        (79, "HIGH"),
        (80, "CRITICAL"),
        (100, "CRITICAL"),
    ],
)
def test_every_severity_threshold(total: int, expected: str) -> None:
    assert severity_band(total) == expected


def test_bucket_maxima_match_the_score_specification() -> None:
    snapshot = _snapshot("MISSING_POLICIES")
    checks, breakdown = deterministic_checks(snapshot, now=NOW)
    # The site keeps its HTML but loses contacts and both policies: 15 of 20.
    assert breakdown.completeness == 15
    assert breakdown.domain == 0
    assert breakdown.category == 0
    assert breakdown.pricing == 0
    assert breakdown.total == 15
    assert checks


def test_young_domain_flags_identity_mismatch_hard_stop() -> None:
    checks, breakdown = deterministic_checks(_snapshot("YOUNG_DOMAIN"), now=NOW)
    assert is_hard_stop("IMPERSONATION")
    assert any(
        item.check_key == "identity_consistency" and item.classification == "IMPERSONATION"
        for item in checks
    )
    assert breakdown.domain == 10  # age plus identity mismatch


def test_price_outlier_is_detected_deterministically() -> None:
    checks, _ = deterministic_checks(_snapshot("PRICE_OUTLIER"), now=NOW)
    outlier = next(item for item in checks if item.check_key == "pricing_outliers")
    assert outlier.classification == "UNREALISTIC_CLAIM"
    assert outlier.detail.startswith("1 catalogue prices")


def test_prohibited_category_and_counterfeit_are_hard_stops() -> None:
    checks, breakdown = deterministic_checks(_snapshot("PROHIBITED_CATEGORY"), now=NOW)
    classifications = {item.classification for item in checks}
    assert "PROHIBITED_CATEGORY" in classifications
    assert "COUNTERFEIT" in classifications
    # The replica catalogue still exists, so category risk is 20 of 30.
    assert breakdown.category == 20
    assert breakdown.total >= 20


def test_claims_risk_is_capped_and_linear() -> None:
    assert claims_risk(0) == 0
    assert claims_risk(1) == 5
    assert claims_risk(3) == 15
    assert claims_risk(9) == 15


def test_escalation_reason_prefers_hard_stops() -> None:
    assert escalation_reason("PROHIBITED_CATEGORY", "LOW") == "PROHIBITED_CATEGORY"
    assert escalation_reason("COUNTERFEIT", "LOW") == "COUNTERFEIT"
    assert escalation_reason("NONE", "CRITICAL") == "CRITICAL_SEVERITY"
    assert escalation_reason("NONE", "HIGH") == "HIGH_SEVERITY"
    assert escalation_reason("NONE", "MEDIUM") is None


def test_hard_stop_classification_set_is_exact() -> None:
    assert (
        frozenset({"PROHIBITED_CATEGORY", "IMPERSONATION", "COUNTERFEIT", "GUARANTEED_RETURN"})
        == HARD_STOP_CLASSIFICATIONS
    )


def test_every_shipped_snapshot_keeps_its_escalation_decision() -> None:
    expected = {
        "COMPLETE_CLEAN": None,
        "MISSING_POLICIES": None,
        "YOUNG_DOMAIN": "IMPERSONATION",
        "PRICE_OUTLIER": None,
        "SUSPICIOUS_CLAIMS": None,
        "PROHIBITED_CATEGORY": "COUNTERFEIT",
    }
    for kind, reason in expected.items():
        checks, breakdown = deterministic_checks(_snapshot(kind), now=NOW)
        stops = [item.classification for item in checks if is_hard_stop(item.classification)]
        assert (
            review_escalation_reason(
                hard_stop_classification=stops[-1] if stops else None,
                severity=severity_band(breakdown.total),
                checks=checks,
            )
            == reason
        ), kind


def test_absent_category_escalates_instead_of_completing() -> None:
    snapshot = _snapshot("COMPLETE_CLEAN")
    del snapshot["category"]
    checks, breakdown = deterministic_checks(snapshot, now=NOW)
    assert not any(is_hard_stop(item.classification) for item in checks)
    assert severity_band(breakdown.total) == "LOW"
    assert (
        review_escalation_reason(
            hard_stop_classification=None,
            severity=severity_band(breakdown.total),
            checks=checks,
        )
        == "CRITICAL_SEVERITY"
    )


@pytest.mark.parametrize(
    ("merchant", "organization", "expected"),
    [
        ("Synthetic Bazaar Demo Org", "Synthetic Bazaar Demo Org", True),
        ("Acme", "ACME Pvt. Ltd.", True),
        ("Acme Home Goods Store", "Acme Home Goods", True),
        ("Synthetic Bazaar Demo Org", "", False),
        ("Synthetic Bazaar Demo Org", "   ", False),
        ("Synthetic Bazaar Demo Org", "Bazaar", False),
        ("Synthetic Bazaar Demo Org", "S", False),
        ("Acme", "Acmeco Ltd", False),
        ("Synthetic Bazaar Demo Org", None, False),
        ("", "Acme", False),
        ("आकाश भंडार", "आकाश भंडार प्राइवेट लिमिटेड", True),
        ("आकाश भंडार", "विकास भंडार", False),
        ("\uff21\uff43\uff4d\uff45", "acme ltd", True),  # full-width letters are the same letters
        ("Cafe\u0301 Noir", "Caf\u00e9 Noir", True),  # combining and precomposed accents
        ("क्\u200dष ट्रेडर्स", "क्ष ट्रेडर्स", True),  # an invisible joiner inside a word
        ("---", "---", False),
        ("\u0301", "\u0301", False),  # a mark alone is not a word
    ],
)
def test_identity_names_must_match_from_the_first_word(
    merchant: object, organization: object, expected: bool
) -> None:
    assert names_consistent(merchant, organization) is expected


def test_empty_registrant_organization_is_impersonation() -> None:
    snapshot = _snapshot("COMPLETE_CLEAN")
    whois = snapshot["whois"]
    assert isinstance(whois, dict)
    whois["registrantOrganization"] = ""
    checks, _ = deterministic_checks(snapshot, now=NOW)
    identity = next(item for item in checks if item.check_key == "identity_consistency")
    assert identity.classification == "IMPERSONATION"


@pytest.mark.parametrize("median", [None, 0, "179900", 10**12])
def test_price_outliers_ignore_the_snapshot_median(median: object) -> None:
    snapshot = _snapshot("PRICE_OUTLIER")
    catalogue = snapshot["catalogue"]
    assert isinstance(catalogue, dict)
    if median is None:
        del catalogue["medianPricePaise"]
    else:
        catalogue["medianPricePaise"] = median
    checks, _ = deterministic_checks(snapshot, now=NOW)
    outlier = next(item for item in checks if item.check_key == "pricing_outliers")
    assert outlier.classification == "UNREALISTIC_CLAIM"
    assert outlier.earned == 0


@pytest.mark.parametrize("created", ["2019-01-01", "2019-01-01T00:00:00"])
def test_whois_date_without_a_timezone_is_read_as_utc(created: str) -> None:
    def age(value: str) -> tuple[str, str]:
        snapshot = _snapshot("COMPLETE_CLEAN")
        whois = snapshot["whois"]
        assert isinstance(whois, dict)
        snapshot["whois"] = {**whois, "createdAt": value}
        checks, _ = deterministic_checks(snapshot, now=NOW)
        result = next(item for item in checks if item.check_key == "domain_age")
        return result.classification, result.detail

    assert age(created) == age("2019-01-01T00:00:00Z")
