"""
Token Price Reporter Agent — tracks LLM token prices over time via LiteLLM GitHub history.

On each weekly run:
  1. Fetch new commits to model_prices_and_context_window.json since last processed commit
  2. For each new commit: parse prices for TRACKED_MODELS, store deltas in token_price_snapshots
  3. Mark each commit as processed in token_price_commits_processed
  4. Generate full JSON report from all historical snapshots in DB
  5. Upload to S3 (timestamped key + overwrite latest.json)
  6. Record run in token_price_reports

Source: https://github.com/BerriAI/litellm (model_prices_and_context_window.json)
GitHub API: unauthenticated = 60 req/h, authenticated = 5000 req/h.
Set GITHUB_TOKEN env var to avoid rate limiting.

S3 key pattern:
  token-prices/reports/YYYY/MM/prices_YYYYMMDD_HHMMSS.json
  token-prices/reports/latest.json   (stable key for portfolio website)
"""

import json
import os
import re
import time
import urllib.error
import urllib.request
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from aiplatform.storage.s3 import S3Client
from aiplatform.storage.token_price_models import (
    TokenPriceCommitProcessed,
    TokenPriceReport,
    TokenPriceSnapshot,
)

# ── Constants ──────────────────────────────────────────────────────────────────

_REPORT_PREFIX = "token-prices/reports"
_LATEST_JSON_KEY = "token-prices/reports/latest.json"
_SCHEMA_VERSION = 1

_GITHUB_API = "https://api.github.com"
_RAW_BASE = "https://raw.githubusercontent.com"
_LITELLM_REPO = "BerriAI/litellm"
_PRICE_FILE = "model_prices_and_context_window.json"
_API_SLEEP = 0.5  # seconds between GitHub API calls

# model_id (LiteLLM key) -> display name. Legacy entries stay so their history
# remains in the report; they are flagged "listed": false once LiteLLM drops them.
DISPLAY_NAMES: dict[str, str] = {
    # OpenAI — current
    "gpt-5.6": "GPT-5.6",
    "gpt-5.6-terra": "GPT-5.6 Terra",
    "gpt-5.6-luna": "GPT-5.6 Luna",
    "gpt-5.5": "GPT-5.5",
    "gpt-5.4": "GPT-5.4",
    "gpt-5.4-mini": "GPT-5.4 mini",
    "gpt-5.4-nano": "GPT-5.4 nano",
    "gpt-5": "GPT-5",
    "gpt-5-mini": "GPT-5 mini",
    "gpt-4.1": "GPT-4.1",
    "o3": "o3",
    "o4-mini": "o4-mini",
    # OpenAI — legacy
    "gpt-4": "GPT-4",
    "gpt-4-turbo": "GPT-4 Turbo",
    "gpt-4o": "GPT-4o",
    "gpt-4o-mini": "GPT-4o mini",
    "gpt-3.5-turbo": "GPT-3.5 Turbo",
    "o1": "o1",
    "o1-mini": "o1-mini",
    "o3-mini": "o3-mini",
    # Anthropic — current
    "claude-fable-5-2": "Claude Fable 5.2",
    "claude-fable-5": "Claude Fable 5",
    "claude-opus-5-5": "Claude Opus 5.5",
    "claude-opus-5": "Claude Opus 5",
    "claude-opus-4-7": "Claude Opus 4.7",
    "claude-sonnet-5-5": "Claude Sonnet 5.5",
    "claude-sonnet-5": "Claude Sonnet 5",
    "claude-sonnet-4-6": "Claude Sonnet 4.6",
    "claude-haiku-5-5": "Claude Haiku 5.5",
    "claude-haiku-4-5": "Claude Haiku 4.5",
    # Anthropic — legacy
    "claude-3-opus-20240229": "Claude 3 Opus",
    "claude-3-sonnet-20240229": "Claude 3 Sonnet",
    "claude-3-haiku-20240307": "Claude 3 Haiku",
    "claude-3-5-sonnet-20240620": "Claude 3.5 Sonnet",
    "claude-3-5-sonnet-20241022": "Claude 3.5 Sonnet v2",
    "claude-3-5-haiku-20241022": "Claude 3.5 Haiku",
    # Google — current
    "gemini/gemini-3.8-flash": "Gemini 3.8 Flash",
    "gemini/gemini-3.7-flash": "Gemini 3.7 Flash",
    "gemini/gemini-3.6-flash": "Gemini 3.6 Flash",
    "gemini/gemini-3.5-flash": "Gemini 3.5 Flash",
    "gemini/gemini-3.5-flash-lite": "Gemini 3.5 Flash-Lite",
    "gemini/gemini-3.1-pro-preview": "Gemini 3.1 Pro (Preview)",
    "gemini/gemini-2.5-pro": "Gemini 2.5 Pro",
    "gemini/gemini-2.5-flash": "Gemini 2.5 Flash",
    "gemini/gemini-2.5-flash-lite": "Gemini 2.5 Flash-Lite",
    # Google — legacy
    "gemini/gemini-pro": "Gemini Pro",
    "gemini/gemini-1.5-pro": "Gemini 1.5 Pro",
    "gemini/gemini-1.5-flash": "Gemini 1.5 Flash",
    "gemini/gemini-2.0-flash": "Gemini 2.0 Flash",
    # Mistral
    "mistral/mistral-large-latest": "Mistral Large",
    "mistral/mistral-medium-latest": "Mistral Medium",
    "mistral/mistral-small-latest": "Mistral Small",
    # xAI
    "xai/grok-4.7": "Grok 4.7",
    # Meta / Groq — legacy
    "groq/llama-3.1-70b-versatile": "Llama 3.1 70B",
    "groq/llama-3.1-8b-instant": "Llama 3.1 8B",
}

TRACKED_MODELS: set[str] = set(DISPLAY_NAMES)

# Prefixes used to suggest new, not yet tracked models in the report
_CANDIDATE_PREFIXES = ("gpt-5", "o5", "claude-", "gemini/gemini-", "mistral/", "xai/grok-")

# Variants that are not separate models for a price comparison
_CANDIDATE_SKIP = re.compile(
    r"latest|preview|beta|experimental|reasoning|cyber|search|chat|tts|robotics|code|"
    r"vibe|glm|gemma|eap|-\d{4}-?\d{2}-?\d{2}|-\d{4}$"
)

# Lambda timeout is 600 s: stop fetching commits after this and resume next run
_TIME_BUDGET_S = 420


def derive_provider(model_id: str) -> str:
    if model_id.startswith(("gpt-", "o1", "o3")):
        return "openai"
    if model_id.startswith("claude-"):
        return "anthropic"
    if model_id.startswith("gemini/"):
        return "google"
    if model_id.startswith("mistral/"):
        return "mistral"
    if model_id.startswith("groq/"):
        return "groq"
    if model_id.startswith("xai/"):
        return "xai"
    return "unknown"


# ── GitHub API helpers ─────────────────────────────────────────────────────────

def _github_headers() -> dict[str, str]:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    token = os.environ.get("GITHUB_TOKEN", "")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _github_get(url: str) -> dict | list:
    req = urllib.request.Request(url, headers=_github_headers())
    with urllib.request.urlopen(req, timeout=30) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_commits_since(since_iso: str) -> list[dict]:
    """Return all commits touching _PRICE_FILE since since_iso, oldest first."""
    commits = []
    page = 1
    url_base = (
        f"{_GITHUB_API}/repos/{_LITELLM_REPO}/commits"
        f"?path={_PRICE_FILE}&per_page=100&since={since_iso}"
    )
    while True:
        page_data = _github_get(f"{url_base}&page={page}")
        if not page_data:
            break
        commits.extend(page_data)
        if len(page_data) < 100:
            break
        page += 1
        time.sleep(_API_SLEEP)
    commits.reverse()  # chronological order
    return commits


def fetch_price_data_at_commit(sha: str) -> dict:
    """Fetch model_prices_and_context_window.json at a specific commit SHA.

    Read from raw.githubusercontent.com, not the REST API: the file is larger than
    1 MB (the contents API then returns empty content), and raw downloads do not
    count against the API rate limit (60 requests/hour without GITHUB_TOKEN), which
    the commit listing already uses up on a catch-up run.
    """
    url = f"{_RAW_BASE}/{_LITELLM_REPO}/{sha}/{_PRICE_FILE}"
    req = urllib.request.Request(url, headers={"User-Agent": "ai-platform-token-price-radar"})
    with urllib.request.urlopen(req, timeout=60) as resp:
        return json.loads(resp.read().decode("utf-8"))


def last_commit_per_day(commits: list[dict]) -> list[dict]:
    """Keep only the last commit of each UTC day (input and output chronological).

    LiteLLM changes the price file several times a day; daily resolution is enough
    for a weekly price report and cuts the downloads (each ~6 MB) by ~5x.
    """
    by_day: dict[str, dict] = {}
    for c in commits:
        by_day[c["commit"]["committer"]["date"][:10]] = c
    return list(by_day.values())


def find_untracked_candidates(price_data: dict) -> list[str]:
    """Chat models of the tracked providers that LiteLLM lists but we don't track yet.

    Dated snapshots, aliases (-latest), previews and special variants are left out;
    regional/bedrock keys don't match the prefixes.
    """
    out = []
    for key, entry in price_data.items():
        if key in TRACKED_MODELS or not isinstance(entry, dict):
            continue
        if entry.get("mode") != "chat" or not key.startswith(_CANDIDATE_PREFIXES):
            continue
        if _CANDIDATE_SKIP.search(key):
            continue
        out.append(key)
    return sorted(out)


def extract_prices(price_data: dict) -> dict[str, dict]:
    """Extract input/output costs and context_window for TRACKED_MODELS only."""
    result: dict[str, dict] = {}
    for model_id in TRACKED_MODELS:
        entry = price_data.get(model_id)
        if not entry:
            continue
        input_cost = entry.get("input_cost_per_token")
        output_cost = entry.get("output_cost_per_token")
        if input_cost is None or output_cost is None:
            continue
        result[model_id] = {
            "input_cost_per_token": float(input_cost),
            "output_cost_per_token": float(output_cost),
            "context_window": entry.get("max_input_tokens") or entry.get("max_tokens"),
        }
    return result


# ── Report builder (shared with backfill script) ───────────────────────────────

def _change_pct(history: list[dict], current_input: float, cutoff: datetime) -> float | None:
    """% change of the input price (per 1M tokens) vs. the latest snapshot older than `cutoff`."""
    older = [s for s in history if s["effective_date"] < cutoff]
    if not older:
        return None
    ref_input = older[-1]["input_cost_per_token"] * 1_000_000
    if ref_input == 0:
        return None
    return round((current_input - ref_input) / ref_input * 100, 1)


def build_report_payload(
    snapshots_by_model: dict[str, list[dict]],
    generated_at: datetime,
    current_catalog: dict | None = None,
) -> dict:
    """
    Build the full JSON report payload from a dict of {model_id: [snapshots sorted by date]}.
    Each snapshot dict: {effective_date, input_cost_per_token, output_cost_per_token,
                         context_window, source_commit_sha}
    current_catalog: the latest LiteLLM price file. When given, each model gets
    "listed" (still in LiteLLM) and "deprecation_date", and the report lists
    untracked candidate models.
    """
    now = generated_at
    cutoff_90d = now - timedelta(days=90)
    cutoff_1y = now - timedelta(days=365)

    models_out = []
    date_range_start: datetime | None = None

    for model_id in sorted(snapshots_by_model.keys()):
        history = snapshots_by_model[model_id]
        if not history:
            continue

        latest = history[-1]
        current_input = latest["input_cost_per_token"] * 1_000_000
        current_output = latest["output_cost_per_token"] * 1_000_000

        first_date = history[0]["effective_date"]
        if date_range_start is None or first_date < date_range_start:
            date_range_start = first_date

        models_out.append({
            "model_id": model_id,
            "provider": derive_provider(model_id),
            "display_name": DISPLAY_NAMES.get(model_id, model_id),
            "current_input_cost_per_1m": round(current_input, 6),
            "current_output_cost_per_1m": round(current_output, 6),
            "context_window": latest.get("context_window"),
            "price_history": [
                {
                    "effective_date": s["effective_date"].isoformat()
                    if isinstance(s["effective_date"], datetime)
                    else s["effective_date"],
                    "input_cost_per_1m": round(s["input_cost_per_token"] * 1_000_000, 6),
                    "output_cost_per_1m": round(s["output_cost_per_token"] * 1_000_000, 6),
                    "commit_sha": s.get("source_commit_sha"),
                }
                for s in history
            ],
            "change_pct_90d": _change_pct(history, current_input, cutoff_90d),
            "change_pct_1y": _change_pct(history, current_input, cutoff_1y),
        })
        if current_catalog is not None:
            entry = current_catalog.get(model_id)
            models_out[-1]["listed"] = bool(entry)
            models_out[-1]["deprecation_date"] = (entry or {}).get("deprecation_date")

    report = {
        "schema_version": _SCHEMA_VERSION,
        "generated_at": generated_at.isoformat(),
        "summary": {
            "model_count": len(models_out),
            "provider_count": len({m["provider"] for m in models_out}),
            "date_range_start": date_range_start.isoformat() if date_range_start else None,
            "date_range_end": generated_at.isoformat(),
        },
        "models": models_out,
    }
    if current_catalog is not None:
        report["untracked_candidates"] = find_untracked_candidates(current_catalog)
    return report


# ── Agent ──────────────────────────────────────────────────────────────────────

@dataclass
class TokenPriceReportResult:
    models_tracked: int = 0
    snapshots_new: int = 0
    commits_processed: int = 0
    json_s3_uri: str = ""
    error: str = ""

    def __str__(self) -> str:
        if self.error:
            return f"error={self.error}"
        return (
            f"models={self.models_tracked} "
            f"snapshots_new={self.snapshots_new} "
            f"commits={self.commits_processed} "
            f"json={self.json_s3_uri}"
        )


class TokenPriceReporterAgent:
    def __init__(self, s3: S3Client | None = None) -> None:
        self._s3 = s3 or S3Client()

    async def run(self, session: AsyncSession) -> TokenPriceReportResult:
        result = TokenPriceReportResult()
        now = datetime.now(UTC)

        # Determine since when to fetch commits. Anchor on the commit date of the
        # newest stored price change, not on processed_at (wall clock): a run that
        # timed out half-way would otherwise leave a gap that is never filled.
        latest_change = await session.scalar(
            select(TokenPriceSnapshot.effective_date)
            .order_by(TokenPriceSnapshot.effective_date.desc())
            .limit(1)
        )
        if latest_change is None:
            since_dt = now - timedelta(days=25 * 30)
        else:
            since_dt = latest_change - timedelta(days=1)
        since_iso = since_dt.strftime("%Y-%m-%dT%H:%M:%SZ")

        # Load already-processed SHAs to skip duplicates
        existing_shas = set(
            await session.scalars(select(TokenPriceCommitProcessed.commit_sha))
        )

        print(f"  [github] fetching commits since {since_iso}")
        try:
            commits = fetch_commits_since(since_iso)
        except urllib.error.URLError as exc:
            result.error = f"GitHub API error: {exc}"
            return result

        commits = last_commit_per_day(commits)
        new_commits = [c for c in commits if c["sha"] not in existing_shas]
        started = time.monotonic()
        latest_price_data: dict | None = None
        latest_price_sha = ""
        print(f"  [github] {len(commits)} commits found, {len(new_commits)} new")

        if not new_commits:
            print("  [github] no new commits — generating report from existing snapshots")
        else:
            # Load latest known price per model from DB for delta comparison
            prev_prices: dict[str, dict] = {}
            rows = await session.execute(
                text("""
                    SELECT DISTINCT ON (model_id) model_id,
                           input_cost_per_token, output_cost_per_token
                    FROM token_price_snapshots
                    ORDER BY model_id, effective_date DESC
                """)
            )
            for row in rows:
                prev_prices[row.model_id] = {
                    "input_cost_per_token": row.input_cost_per_token,
                    "output_cost_per_token": row.output_cost_per_token,
                }

            for commit in new_commits:
                if time.monotonic() - started > _TIME_BUDGET_S:
                    print("  [github] time budget reached — resuming on next run")
                    break
                sha = commit["sha"]
                committed_at_str = commit["commit"]["committer"]["date"]
                committed_at = datetime.fromisoformat(committed_at_str.replace("Z", "+00:00"))

                try:
                    price_data = fetch_price_data_at_commit(sha)
                    time.sleep(_API_SLEEP)
                except Exception as exc:
                    print(f"  [warn] failed to fetch {sha[:8]}: {exc} — skipping")
                    continue

                latest_price_data, latest_price_sha = price_data, sha
                prices = extract_prices(price_data)
                new_snapshots = 0

                for model_id, price in prices.items():
                    prev = prev_prices.get(model_id)
                    if prev and (
                        prev["input_cost_per_token"] == price["input_cost_per_token"]
                        and prev["output_cost_per_token"] == price["output_cost_per_token"]
                    ):
                        continue  # no change

                    # Upsert — UNIQUE constraint (model_id, effective_date) as safety net
                    stmt = pg_insert(TokenPriceSnapshot).values(
                        id=uuid.uuid4(),
                        model_id=model_id,
                        provider=derive_provider(model_id),
                        input_cost_per_token=price["input_cost_per_token"],
                        output_cost_per_token=price["output_cost_per_token"],
                        context_window=price.get("context_window"),
                        effective_date=committed_at,
                        source_commit_sha=sha,
                        source="litellm_github",
                        created_at=now,
                    ).on_conflict_do_nothing(constraint="uq_token_price_model_date")
                    await session.execute(stmt)

                    prev_prices[model_id] = price
                    new_snapshots += 1

                result.snapshots_new += new_snapshots

                session.add(TokenPriceCommitProcessed(commit_sha=sha, processed_at=now))
                await session.commit()  # commit immediately — safe resume on Lambda timeout
                result.commits_processed += 1
                print(f"  [commit] {sha[:8]} ({committed_at.date()}) → {new_snapshots} price changes")

        # Build report from all historical snapshots
        all_snapshots = await session.scalars(
            select(TokenPriceSnapshot).order_by(
                TokenPriceSnapshot.model_id, TokenPriceSnapshot.effective_date
            )
        )

        snapshots_by_model: dict[str, list[dict]] = {}
        total_snapshots = 0
        for snap in all_snapshots:
            snapshots_by_model.setdefault(snap.model_id, []).append({
                "effective_date": snap.effective_date,
                "input_cost_per_token": snap.input_cost_per_token,
                "output_cost_per_token": snap.output_cost_per_token,
                "context_window": snap.context_window,
                "source_commit_sha": snap.source_commit_sha,
            })
            total_snapshots += 1

        result.models_tracked = len(snapshots_by_model)
        if commits and latest_price_sha != commits[-1]["sha"]:
            try:
                latest_price_data = fetch_price_data_at_commit(commits[-1]["sha"])
            except Exception as exc:
                print(f"  [warn] could not load current catalog: {exc}")
        report = build_report_payload(snapshots_by_model, now, latest_price_data)

        # Upload to S3
        ts = now.strftime("%Y%m%d_%H%M%S")
        date_path = now.strftime("%Y/%m")
        json_key = f"{_REPORT_PREFIX}/{date_path}/prices_{ts}.json"
        json_bytes = json.dumps(report, indent=2, ensure_ascii=False).encode("utf-8")

        result.json_s3_uri = await self._s3.upload(json_key, json_bytes, "application/json")
        print(f"  [s3] {result.json_s3_uri}")

        await self._s3.upload(_LATEST_JSON_KEY, json_bytes, "application/json")
        print(f"  [s3] latest key updated → {_LATEST_JSON_KEY}")

        # Record report run
        session.add(TokenPriceReport(
            generated_at=now,
            s3_key_json=json_key,
            model_count=result.models_tracked,
            snapshot_count=total_snapshots,
            report_schema_version=_SCHEMA_VERSION,
        ))

        return result
