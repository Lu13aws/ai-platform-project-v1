"""
Synthesis Notifier: one SNS mail per synthesis run, and one when the run fails.

Same topic as the other pipelines (SNS_TOPIC_ARN, set by the deploy script). The mail is the
owner's cue to review the draft: what passed, what was withheld and why, where the files are.
A failed verifier (for example a missing Anthropic key) is called out, because then nothing can pass.

A run killed by the Lambda timeout or out of memory never reaches the handler's error path; the
CloudWatch alarm ai-platform-synthesis-pipeline-errors (scripts/deploy_synthesis_pipeline.py) mails then.

Skips quietly without SNS_TOPIC_ARN (local runs). Never raises: a mail problem must not fail the run.
"""

import os

import boto3

from aiplatform.settings import settings

_SUBJECT_CHARS = 100  # SNS limit
_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe", "Ü": "Ue", "ß": "ss"})
_LOG_GROUP = "/aws/lambda/ai-platform-synthesis-pipeline"


def ascii_subject(text: str) -> str:
    """SNS accepts only ASCII in the subject (the message body may be UTF-8)."""
    return text.translate(_UMLAUTS).encode("ascii", "ignore").decode()[:_SUBJECT_CHARS]


def _s3(key: str | None) -> str | None:
    return f"s3://{settings.s3_bucket_name}/{key}" if key else None


def _reason(insight: dict) -> str:
    v = insight["verification"]
    if v.get("rule_failures"):
        return "Regel: " + "; ".join(v["rule_failures"])
    verifier = v.get("verifier") or {}
    return f"Verifier ({verifier.get('verdict')}): {verifier.get('reason')}"


def verifier_failed(report: dict) -> str | None:
    """The verifier's error if it could not run, else None."""
    for ins in report.get("withheld", []):
        reason = str((ins["verification"].get("verifier") or {}).get("reason") or "")
        if reason.startswith(("verifier failed", "verifier unavailable")):
            return reason
    return None


def success_message(digest: dict, report: dict) -> tuple[str, str]:
    month = digest["period"]["month"]
    cov = digest["coverage"]
    passed, withheld = report["insights"], report.get("withheld", [])
    broken = verifier_failed(report)

    status = "Verifier ausgefallen" if broken else ("Prüfung offen" if passed else "keine Erkenntnis")
    noun = "Erkenntnis" if len(passed) == 1 else "Erkenntnisse"
    subject = f"Synthese {month}: {len(passed)} {noun}, {len(withheld)} zurückgehalten - {status}"

    lines = [
        f"Synthese {month} (Phase 7, interner Entwurf, nicht veröffentlicht)",
        "=" * 60,
        "",
    ]
    if broken:
        lines += [
            "ACHTUNG: Der Verifier konnte nicht laufen, deshalb kann keine Erkenntnis bestehen.",
            f"  {broken[:200]}",
            "  Prüfe ANTHROPIC_API_KEY in Secrets Manager (ai-platform/app-secrets) und in .env.",
            "",
        ]
    lines += [
        "Digest (beide Radars, ohne LLM):",
        f"  neue Radar-Einträge  : {cov['radar_new']}",
        f"  Kategoriewechsel     : {cov['radar_moves']}",
        f"  Competitor-Signale   : {cov['competitor_signals']}",
        f"  Firmen in beiden     : {cov['companies_in_both_domains']}",
        "",
        f"Bestanden ({len(passed)}) - bitte prüfen:",
    ]
    for ins in passed:
        lines.append(f"  [{ins['company']}] {ins['headline']}")
        lines.append(f"      {ins['summary']}")
        for c in ins["citations"]:
            source = "Radar" if c["domain"] == "technology_radar" else "Competitor"
            lines.append(f"      - {source} {c['date']}: {c['title']}" + (f" ({c['url']})" if c.get("url") else ""))
    if not passed:
        lines.append(f"  - {report.get('empty_reason') or 'keine'}")

    lines += ["", f"Zurückgehalten ({len(withheld)}):"]
    for ins in withheld:
        lines.append(f"  [{ins['company'] or '?'}] {ins['headline'] or '(ohne Titel)'}")
        lines.append(f"      {_reason(ins)[:240]}")
    if not withheld:
        lines.append("  - keine")

    draft = _s3(report.get("s3_key"))
    digest_files = [_s3(k) for k in digest.get("s3_keys") or []]
    lines += ["", "Dateien:"]
    for path in [draft, *digest_files]:
        if path:
            lines.append(f"  {path}")
    if draft:
        lines += ["", "Entwurf herunterladen:", f"  aws s3 cp {draft} ."]
    lines += ["", f"LLM-Aufrufe: {report['run']['llm_calls']}"]
    return ascii_subject(subject), "\n".join(lines)


def failure_message(month: str, action: str, error: str) -> tuple[str, str]:
    subject = f"Synthese {month}: FEHLGESCHLAGEN ({action})"
    lines = [
        f"Der Synthese-Lauf für {month} ist fehlgeschlagen (Aktion: {action}).",
        "",
        "Fehler:",
        f"  {error[:1000]}",
        "",
        "Details im Log:",
        f"  aws logs tail {_LOG_GROUP} --since 1h --region {settings.aws_region}",
        "",
        "Erneut starten, sobald behoben:",
        '  aws lambda invoke --function-name ai-platform-synthesis-pipeline '
        f'--cli-binary-format raw-in-base64-out --payload \'{{"action":"{action}","month":"{month}"}}\' out.json',
    ]
    return ascii_subject(subject), "\n".join(lines)


def notify(subject: str, message: str) -> bool:
    topic_arn = os.environ.get("SNS_TOPIC_ARN", "")
    if not topic_arn:
        print("  [notify] SNS_TOPIC_ARN not set - skipping notification")
        return False
    try:
        boto3.client("sns", region_name=settings.aws_region).publish(
            TopicArn=topic_arn, Subject=ascii_subject(subject), Message=message)
        print(f"  [notify] sent: {subject}")
        return True
    except Exception as exc:
        print(f"  [notify] SNS publish failed: {type(exc).__name__}: {exc}")
        return False
