#!/usr/bin/env python3
"""
Local preview of the Phase 7 outputs for one month, from the report JSONs on S3 (read-only).

The database is in a private VPC, so this rebuilds the same rows from the radar and competitor
reports. Record IDs are synthetic ("preview:..."). Nothing is uploaded; files go to --out.

  digest (default)  - monthly signal digest, no LLM
  --synthesize      - also run the SynthesisAgent on the digest: 1 generator call (LLM_PROVIDER)
                      + at most 1 verifier call (the other provider)

Usage:
    uv run python scripts/synthesis_preview.py --month 2026-11 --out <dir> [--synthesize]
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

import boto3

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from aiplatform.agents.synthesis_digest import (  # noqa: E402
    build_digest,
    load_from_s3_reports,
    render_html,
)
from aiplatform.settings import settings  # noqa: E402


def _load_reports(s3, prefix: str, name_prefix: str) -> list[dict]:
    reports = []
    for page in s3.get_paginator("list_objects_v2").paginate(Bucket=settings.s3_bucket_name, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.rsplit("/", 1)[-1].startswith(name_prefix) and key.endswith(".json"):
                body = s3.get_object(Bucket=settings.s3_bucket_name, Key=key)["Body"].read()
                reports.append(json.loads(body))
    return reports


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--month", required=True, help="YYYY-MM")
    parser.add_argument("--out", type=Path, required=True, help="output folder")
    parser.add_argument("--synthesize", action="store_true", help="also run the SynthesisAgent (LLM calls)")
    parser.add_argument("--verifier", metavar="PROVIDER:MODEL",
                        help="local evaluation only: verifier stand-in, e.g. openai:gpt-6.1-terra. The pipeline "
                             "always verifies on the other provider; the report names the one used.")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)

    s3 = boto3.client("s3", region_name=settings.aws_region)
    radar = _load_reports(s3, "radar/reports/", "radar_")
    competitor = _load_reports(s3, "competitor/reports/", "competitor_")
    history, details, signals = load_from_s3_reports(radar, competitor, args.month)
    digest = build_digest(args.month, history, details, signals, source="s3-preview")

    stem = args.out / f"digest_{args.month.replace('-', '')}"
    stem.with_suffix(".json").write_text(json.dumps(digest, indent=2, ensure_ascii=False), encoding="utf-8")
    stem.with_suffix(".html").write_text(render_html(digest), encoding="utf-8")
    print(json.dumps(digest["coverage"], indent=2))
    for c in digest["companies"]:
        print(f"  {c['company']:11} radar {len(c['radar']):3}  competitor {len(c['competitor']):3}"
              f"{'  both' if c['both_domains'] else ''}")
    print(f"written: {stem}.json / .html")

    if args.synthesize:
        from aiplatform.agents.synthesis_agent import SynthesisAgent

        verifier = None
        if args.verifier:
            from aiplatform.llm import OpenAIProvider

            provider, model = args.verifier.split(":", 1)
            if provider != "openai":
                raise SystemExit("--verifier supports openai:<model> only")
            verifier = OpenAIProvider(api_key=settings.openai_api_key.get_secret_value(), chat_model=model,
                                      embedding_model=settings.openai_embedding_model, temperature=0.0,
                                      max_tokens=settings.llm_max_tokens)
        report = asyncio.run(SynthesisAgent(verifier=verifier).run(digest))
        path = args.out / f"synthesis_{args.month.replace('-', '')}.json"
        path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"\nsynthesis: {len(report['insights'])} passed, {report['withheld_count']} withheld, "
              f"llm calls {report['run']['llm_calls']}")
        for ins in report["insights"] + report.get("withheld", []):
            v = ins["verification"]
            status = "PASS" if ins in report["insights"] else "WITHHELD"
            print(f"  [{status}] {ins['company']}: {ins['headline']}")
            print(f"      rules={v['rules_passed']} {v.get('rule_failures') or ''} "
                  f"verifier={(v.get('verifier') or {}).get('verdict')}: {(v.get('verifier') or {}).get('reason')}")
        print(f"written: {path}")


if __name__ == "__main__":
    main()
