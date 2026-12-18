"""Synthesis mail: content of success and failure mails, ASCII subject, and when the handler sends."""

from aiplatform.agents import synthesis_notifier as n

DIGEST = {
    "period": {"month": "2026-12"},
    "coverage": {"radar_new": 24, "radar_moves": 1, "competitor_signals": 98, "companies_in_both_domains": 4},
    "s3_keys": ["synthesis/digest/2026/12/digest_202612.json", "synthesis/digest/2026/12/digest_202612.html"],
}


def _insight(company, headline, rule_failures=None, verifier=None):
    return {"company": company, "headline": headline, "summary": "Zwei Beobachtungen.",
            "citations": [{"domain": "technology_radar", "date": "2026-12-07", "title": "Gemini 4 Live: new in Trial",
                           "url": None},
                          {"domain": "competitor_radar", "date": "2026-12-07", "title": "Gemini 4 Live Launch",
                           "url": "https://blog.google/x"}],
            "verification": {"rules_passed": not rule_failures, "rule_failures": rule_failures or [],
                             "verifier": verifier, "human_review": None}}


def _report(passed, withheld):
    return {"insights": passed, "withheld": withheld, "withheld_count": len(withheld),
            "empty_reason": None if passed else "No connection passed verification this month.",
            "run": {"llm_calls": 2}, "s3_key": "synthesis/drafts/2026/12/synthesis_202612.json"}


def test_success_mail_lists_insights_withheld_reasons_and_files():
    report = _report(
        [_insight("Google", "Gemini 4 Live: Radar und Launch",
                  verifier={"verdict": "supported", "reason": "ok"})],
        [_insight("OpenAI", "GPT-6.3 und Umsatz", rule_failures=["radar and competitor records share no topic"])],
    )
    subject, body = n.success_message(DIGEST, report)
    assert subject == "Synthese 2026-12: 1 Erkenntnis, 1 zurueckgehalten - Pruefung offen"
    assert "[Google] Gemini 4 Live: Radar und Launch" in body
    assert "Competitor 2026-12-07: Gemini 4 Live Launch (https://blog.google/x)" in body
    assert "Regel: radar and competitor records share no topic" in body
    assert "s3://ai-platform-documents-dev/synthesis/drafts/2026/12/synthesis_202612.json" in body
    assert "digest_202612.html" in body
    assert "ACHTUNG" not in body


def test_failed_verifier_is_called_out():
    report = _report([], [_insight("Google", "x", verifier={
        "verdict": "not_supported", "reason": "verifier failed: AuthenticationError: invalid x-api-key"})])
    subject, body = n.success_message(DIGEST, report)
    assert subject == "Synthese 2026-12: 0 Erkenntnisse, 1 zurueckgehalten - Verifier ausgefallen"
    assert "ACHTUNG: Der Verifier konnte nicht laufen" in body and "ANTHROPIC_API_KEY" in body
    assert n.verifier_failed(_report([], [_insight("G", "x", verifier={"verdict": "not_supported",
                                                                    "reason": "adds facts"})])) is None


def test_empty_month_says_why():
    _, body = n.success_message(DIGEST, _report([], []))
    assert "No connection passed verification this month." in body
    assert "Zurückgehalten (0):\n  - keine" in body


def test_failure_mail_has_error_and_rerun_command():
    subject, body = n.failure_message("2026-12", "synthesize", "OperationalError: connection refused")
    assert subject == "Synthese 2026-12: FEHLGESCHLAGEN (synthesize)"
    assert "OperationalError: connection refused" in body
    assert "aws logs tail /aws/lambda/ai-platform-synthesis-pipeline" in body
    assert '"month":"2026-12"' in body


def test_subjects_are_ascii_and_short():
    assert n.ascii_subject("Prüfung für Größe – ok") == "Pruefung fuer Groesse  ok"
    assert len(n.ascii_subject("x" * 300)) == 100


def test_notify_skips_without_topic(monkeypatch):
    monkeypatch.delenv("SNS_TOPIC_ARN", raising=False)
    assert n.notify("s", "m") is False


def test_notify_publishes_ascii_subject_and_never_raises(monkeypatch):
    sent = {}

    class FakeSNS:
        def publish(self, **kwargs):
            sent.update(kwargs)

    monkeypatch.setenv("SNS_TOPIC_ARN", "arn:aws:sns:eu-central-1:000000000000:test")
    monkeypatch.setattr(n.boto3, "client", lambda *a, **k: FakeSNS())
    assert n.notify("Synthese: Prüfung", "Text mit Ümlaut") is True
    assert sent["Subject"] == "Synthese: Pruefung" and sent["Message"] == "Text mit Ümlaut"

    class BrokenSNS:
        def publish(self, **kwargs):
            raise RuntimeError("throttled")

    monkeypatch.setattr(n.boto3, "client", lambda *a, **k: BrokenSNS())
    assert n.notify("s", "m") is False


# --- handler: failure mail, and "notify": false ------------------------------------------------


def test_handler_mails_a_failure_unless_switched_off(monkeypatch):
    from apps.synthesis_pipeline import lambda_handler as h

    mails = []
    monkeypatch.setattr(h.synthesis_notifier, "notify", lambda s, m: mails.append(s) or True)

    async def broken_run(*args, **kwargs):
        raise ConnectionError("database unreachable")

    monkeypatch.setattr(h, "_run", broken_run)
    result = h.handler({"action": "synthesize", "month": "2026-12"}, None)
    assert result["status"] == "error"
    assert mails == ["Synthese 2026-12: FEHLGESCHLAGEN (synthesize)"]

    h.handler({"action": "synthesize", "month": "2026-12", "notify": False}, None)
    assert len(mails) == 1
