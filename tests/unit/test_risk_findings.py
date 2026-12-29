import pytest
from relaypay.risk_review.findings import (
    ModelFinding,
    ModelFindings,
    deterministic_findings,
    findings_prompt,
    redacted_snapshot_text,
    validate_model_findings,
)


def _snapshot(kind: str) -> dict[str, object]:
    from apps.merchant_site.main import _snapshot

    return _snapshot(kind)  # type: ignore[arg-type]


def test_prompt_is_injection_delimited_and_pii_tokenized() -> None:
    snapshot = _snapshot("COMPLETE_CLEAN")
    prompt = findings_prompt(snapshot)
    assert "<relaypay-untrusted-evidence>" in prompt
    assert "support@synthetic-bazaar.example" not in prompt
    assert "{{PII_1}}" in prompt


def test_findings_must_quote_the_snapshot_verbatim() -> None:
    snapshot = _snapshot("SUSPICIOUS_CLAIMS")
    findings = deterministic_findings(snapshot)
    validated = validate_model_findings(findings, snapshot)
    assert any(item.classification == "GUARANTEED_RETURN" for item in validated)
    for finding in validated:
        assert finding.quote in redacted_snapshot_text(snapshot)


def test_invented_quotes_are_rejected() -> None:
    snapshot = _snapshot("COMPLETE_CLEAN")
    findings = ModelFindings(
        findings=[
            ModelFinding(
                classification="UNREALISTIC_CLAIM",
                quote="This merchant is definitely fraudulent and fake.",
                sourcePath="claims",
            )
        ]
    )
    with pytest.raises(ValueError, match="verbatim"):
        validate_model_findings(findings, snapshot)


def test_every_suspicious_fixture_produces_findings_and_clean_does_not() -> None:
    assert deterministic_findings(_snapshot("COMPLETE_CLEAN")).findings == []
    assert len(deterministic_findings(_snapshot("SUSPICIOUS_CLAIMS")).findings) >= 2
    assert len(deterministic_findings(_snapshot("PROHIBITED_CATEGORY")).findings) >= 1
