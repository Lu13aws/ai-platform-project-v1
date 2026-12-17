"""
Monthly signal digest: per tracked company, what both radars recorded in one month. No LLM.

This is the first Phase 7 output and the input of the SynthesisAgent. It only lists and counts;
it never connects two records (that is the agent's job, and it has to be verified).

Per company (the six of synthesis_entities.COMPANIES):
  radar       - technologies that entered the Technology Radar this month, and category moves
                that held in the following run. Spelling variants count once (radar_normalize).
                Generic names are left out.
  competitor  - Competitor Radar signals of the month; duplicates and "pricing page updated"
                signals (no price in them) are left out.

Every item carries the ID of its database record, so the SynthesisAgent can cite it and the
deterministic rules can check the citation. Two loaders build the same rows:
  load_from_db()          - in the Lambda (the database is in a private VPC)
  load_from_s3_reports()  - local preview from the report JSONs; record IDs are synthetic
                            ("preview:...") because the reports carry none
"""

import hashlib
import html
import json
from collections import Counter, defaultdict
from datetime import UTC, date, datetime, timedelta
from urllib.parse import urlparse

from aiplatform.agents.radar_normalize import entry_key, is_generic
from aiplatform.agents.synthesis_entities import COMPANIES, companies_for_vendor

DIGEST_SCHEMA_VERSION = 1
EXCERPT_CHARS = 300
_IMPACT_ORDER = {"High": 0, "Medium": 1, "Low": 2}
# a move must still hold in the next weekly run; look this far past the month end for it
_CONFIRM_DAYS = 8


def month_bounds(month: str) -> tuple[date, date]:
    """'2026-11' -> (2026-11-01, 2026-11-30)."""
    first = datetime.strptime(month, "%Y-%m").date()
    nxt = (first.replace(day=28) + timedelta(days=4)).replace(day=1)
    return first, nxt - timedelta(days=1)


def previous_month(today: date) -> str:
    return (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")


def _domain(url: str | None) -> str | None:
    if not url:
        return None
    host = urlparse(url).netloc.lower()
    return host[4:] if host.startswith("www.") else host or None


def _excerpt(text: str | None) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= EXCERPT_CHARS else text[: EXCERPT_CHARS - 1].rstrip() + "…"


# ------------------------------------------------------------------
# Radar events
# ------------------------------------------------------------------


def radar_events(history: list[dict], month: str, details: dict | None = None) -> tuple[list[dict], Counter]:
    """New technologies and confirmed category moves of tracked companies in `month`.

    history: radar_entry_history rows (id, run_date, technology_name, vendor, category,
             signal_count), including runs before the month (to know what is new) and up to
             _CONFIRM_DAYS after it (to confirm moves).
    details: entry_key -> {"excerpt", "source_domains", "urls"} from the month's radar signals.
    """
    details = details or {}
    first, last = month_bounds(month)
    skipped: Counter = Counter()

    # one timeline per technology key; several spellings on one run date -> the row with most signals
    timeline: dict[tuple[str, str], dict[date, dict]] = defaultdict(dict)
    for row in history:
        key = entry_key(row["technology_name"], row["vendor"])
        kept = timeline[key].get(row["run_date"])
        if kept is None or (row.get("signal_count") or 0) > (kept.get("signal_count") or 0):
            timeline[key][row["run_date"]] = row
    run_dates = sorted({r["run_date"] for r in history})
    first_run = run_dates[0] if run_dates else None

    events: list[dict] = []
    for key, by_date in timeline.items():
        dates = sorted(by_date)
        settled = by_date[dates[0]]["category"]  # last category that held for two runs
        for i, run_date in enumerate(dates):
            row = by_date[run_date]
            later = [d for d in run_dates if d > run_date]
            nxt = by_date.get(later[0], {}).get("category") if later else None
            moved = i > 0 and row["category"] != settled
            prev = settled
            if moved and nxt == row["category"]:
                settled = row["category"]  # a confirmed move; one-run flips leave `settled` alone
            if not first <= run_date <= last or not companies_for_vendor(row["vendor"]):
                continue
            companies = companies_for_vendor(row["vendor"])
            if i == 0:
                if run_date == first_run:
                    continue  # the first run ever: everything would look new
                kind, change, prev = "new", f"new in {row['category']}", None
            elif moved:
                if not later:
                    skipped["move_unconfirmed"] += 1
                    continue
                if nxt != row["category"]:
                    skipped["move_reversed"] += 1
                    continue
                kind, change = "move", f"{prev} → {row['category']}"
            else:
                continue
            if is_generic(row["technology_name"], row["vendor"]):
                skipped["generic"] += 1
                continue
            info = details.get(key, {})
            for company in companies:
                events.append({
                    "domain": "technology_radar",
                    "record_id": str(row["id"]),
                    "company": company,
                    "date": run_date.isoformat(),
                    "kind": kind,
                    "technology": row["technology_name"],
                    "category": row["category"],
                    "previous_category": prev,
                    "title": f"{row['technology_name']}: {change}",
                    "excerpt": info.get("excerpt", ""),
                    "source_domains": sorted(info.get("source_domains", [])),
                    "url": (info.get("urls") or [None])[0],
                })
    events.sort(key=lambda e: (e["company"], e["date"], e["technology"].lower()))
    return events, skipped


# ------------------------------------------------------------------
# Competitor signals
# ------------------------------------------------------------------


def competitor_items(signals: list[dict], month: str) -> tuple[list[dict], Counter]:
    """The month's competitor signals: one per (company, url, title), no empty pricing signals."""
    first, last = month_bounds(month)
    seen: set = set()
    items: list[dict] = []
    excluded: Counter = Counter()
    for s in sorted(signals, key=lambda s: s["signal_date"]):
        day = s["signal_date"].date() if isinstance(s["signal_date"], datetime) else s["signal_date"]
        if not first <= day <= last or s["company_name"] not in COMPANIES:
            continue
        key = (s["company_name"], s.get("url"), s["title"].strip().lower())
        if key in seen:
            excluded["duplicate"] += 1
            continue
        seen.add(key)
        if s["signal_type"] == "pricing_change" and s["title"].endswith("pricing page updated"):
            excluded["pricing_page_updated"] += 1
            continue
        items.append({
            "domain": "competitor_radar",
            "record_id": str(s["id"]),
            "company": s["company_name"],
            "date": day.isoformat(),
            "signal_type": s["signal_type"],
            "impact": s.get("impact_level"),
            "title": s["title"],
            "excerpt": _excerpt(s.get("summary")),
            "url": s.get("url"),
        })
    items.sort(key=lambda i: (i["company"], _IMPACT_ORDER.get(i["impact"], 3), i["date"]))
    return items, excluded


# ------------------------------------------------------------------
# Digest
# ------------------------------------------------------------------


def build_digest(month: str, history: list[dict], radar_details: dict, competitor_signals: list[dict],
                 source: str) -> dict:
    first, last = month_bounds(month)
    events, radar_skipped = radar_events(history, month, radar_details)
    items, excluded = competitor_items(competitor_signals, month)
    companies = []
    for company in COMPANIES:
        radar = [e for e in events if e["company"] == company]
        competitor = [i for i in items if i["company"] == company]
        companies.append({
            "company": company,
            "both_domains": bool(radar and competitor),
            "radar": radar,
            "competitor": competitor,
        })
    return {
        "schema_version": DIGEST_SCHEMA_VERSION,
        "kind": "digest",
        "period": {"month": month, "from": first.isoformat(), "to": last.isoformat()},
        "generated_at": datetime.now(UTC).isoformat(),
        "source": source,
        "domains": ["technology_radar", "competitor_radar"],
        "coverage": {
            "radar_new": sum(1 for e in events if e["kind"] == "new"),
            "radar_moves": sum(1 for e in events if e["kind"] == "move"),
            "competitor_signals": len(items),
            "companies_in_both_domains": sum(1 for c in companies if c["both_domains"]),
            "excluded": dict(radar_skipped + excluded),
        },
        "companies": companies,
    }


def digest_keys(month: str) -> tuple[str, str]:
    yyyy, mm = month.split("-")
    base = f"synthesis/digest/{yyyy}/{mm}/digest_{yyyy}{mm}"
    return f"{base}.json", f"{base}.html"


def render_html(digest: dict) -> str:
    """Plain internal page: one section per company, radar first, then competitor signals."""
    esc = html.escape
    month = digest["period"]["month"]
    cov = digest["coverage"]

    def link(item: dict, text: str) -> str:
        return f'<a href="{esc(item["url"])}">{esc(text)}</a>' if item.get("url") else esc(text)

    parts = [
        "<!DOCTYPE html><html lang='en'><head><meta charset='utf-8'>",
        f"<title>Signal digest {esc(month)}</title>",
        "<style>body{font-family:system-ui,sans-serif;max-width:960px;margin:2rem auto;padding:0 1rem;"
        "color:#1f2328}h2{margin-top:2rem;border-bottom:1px solid #d0d7de}table{border-collapse:collapse;"
        "width:100%}td,th{text-align:left;padding:.3rem .5rem;border-bottom:1px solid #eaeef2;"
        "vertical-align:top;font-size:.9rem}th{color:#59636e;font-weight:600}.muted{color:#59636e}"
        ".tag{font-size:.75rem;padding:0 .35rem;border:1px solid #d0d7de;border-radius:4px}</style>",
        "</head><body>",
        f"<h1>Signal digest {esc(month)}</h1>",
        f"<p class='muted'>Internal. Technology Radar and Competitor Radar, listed per company; "
        f"no connections drawn. Source: {esc(digest['source'])}. Generated {esc(digest['generated_at'][:16])} UTC.</p>",
        f"<p>{cov['radar_new']} new radar entries, {cov['radar_moves']} confirmed moves, "
        f"{cov['competitor_signals']} competitor signals; {cov['companies_in_both_domains']} of "
        f"{len(digest['companies'])} companies appear in both radars. Left out: "
        f"{esc(', '.join(f'{k} {v}' for k, v in sorted(cov['excluded'].items())) or 'nothing')}.</p>",
    ]
    for c in digest["companies"]:
        flag = " <span class='tag'>both radars</span>" if c["both_domains"] else ""
        parts.append(f"<h2>{esc(c['company'])}{flag}</h2>")
        parts.append(f"<h3>Technology Radar ({len(c['radar'])})</h3>")
        if c["radar"]:
            parts.append("<table><tr><th>Run</th><th>Change</th><th>Why (radar summary)</th></tr>")
            for e in c["radar"]:
                parts.append(f"<tr><td>{esc(e['date'])}</td><td>{link(e, e['title'])}</td>"
                             f"<td>{esc(e['excerpt'])}</td></tr>")
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>No new entries or confirmed moves.</p>")
        parts.append(f"<h3>Competitor Radar ({len(c['competitor'])})</h3>")
        if c["competitor"]:
            parts.append("<table><tr><th>Date</th><th>Impact</th><th>Type</th><th>Signal</th></tr>")
            for i in c["competitor"]:
                parts.append(f"<tr><td>{esc(i['date'])}</td><td>{esc(i['impact'] or '')}</td>"
                             f"<td>{esc(i['signal_type'])}</td><td>{link(i, i['title'])}<br>"
                             f"<span class='muted'>{esc(i['excerpt'])}</span></td></tr>")
            parts.append("</table>")
        else:
            parts.append("<p class='muted'>No signals.</p>")
    parts.append("</body></html>")
    return "\n".join(parts)


# ------------------------------------------------------------------
# Loaders
# ------------------------------------------------------------------


async def load_from_db(session, month: str) -> tuple[list[dict], dict, list[dict]]:
    """History up to the confirmation window, the month's radar signals, the month's competitor signals."""
    from sqlalchemy import select

    from aiplatform.storage.competitor_models import CompetitorSignal
    from aiplatform.storage.radar_models import (
        RadarEntryHistory,
        RadarSignal,
        RadarSource,
        RawArticle,
    )

    first, last = month_bounds(month)
    start = datetime.combine(first, datetime.min.time(), UTC)
    end = datetime.combine(last + timedelta(days=1), datetime.min.time(), UTC)

    h = RadarEntryHistory
    history = [
        {"id": r.id, "run_date": r.run_date, "technology_name": r.technology_name, "vendor": r.vendor,
         "category": r.category, "signal_count": r.signal_count}
        for r in (await session.execute(
            select(h.id, h.run_date, h.technology_name, h.vendor, h.category, h.signal_count)
            .where(h.run_date <= last + timedelta(days=_CONFIRM_DAYS))
        )).all()
    ]

    details: dict = defaultdict(lambda: {"excerpt": "", "source_domains": set(), "urls": []})
    radar_rows = (await session.execute(
        select(RadarSignal.technology_name, RadarSignal.vendor, RadarSignal.signal_text,
               RadarSource.url.label("source_url"), RawArticle.url.label("article_url"))
        .outerjoin(RadarSource, RadarSignal.source_id == RadarSource.id)
        .outerjoin(RawArticle, RadarSignal.article_id == RawArticle.id)
        .where(RadarSignal.signal_date >= start, RadarSignal.signal_date < end)
        .order_by(RadarSignal.signal_date.desc())
    )).all()
    for r in radar_rows:
        d = details[entry_key(r.technology_name, r.vendor)]
        d["excerpt"] = d["excerpt"] or _excerpt(r.signal_text)
        if domain := _domain(r.article_url or r.source_url):
            d["source_domains"].add(domain)
        if r.article_url and r.article_url not in d["urls"]:
            d["urls"].append(r.article_url)

    c = CompetitorSignal
    competitor = [
        {"id": r.id, "company_name": r.company_name, "signal_type": r.signal_type, "title": r.title,
         "summary": r.summary, "url": r.url, "signal_date": r.signal_date, "impact_level": r.impact_level}
        for r in (await session.execute(
            select(c.id, c.company_name, c.signal_type, c.title, c.summary, c.url, c.signal_date, c.impact_level)
            .where(c.signal_date >= start, c.signal_date < end)
        )).all()
    ]
    return history, dict(details), competitor


def _preview_id(*parts) -> str:
    return "preview:" + hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:12]


def load_from_s3_reports(radar_reports: list[dict], competitor_reports: list[dict], month: str
                         ) -> tuple[list[dict], dict, list[dict]]:
    """Same rows as load_from_db, rebuilt from report JSONs (local preview; synthetic IDs)."""
    from aiplatform.agents.radar_history import rows_from_reports

    _, last = month_bounds(month)
    cutoff = last + timedelta(days=_CONFIRM_DAYS)
    history = [
        {**r, "id": _preview_id("radar", r["technology_name"], r["vendor"], r["run_date"])}
        for r in rows_from_reports(radar_reports) if r["run_date"] <= cutoff
    ]
    details: dict = {}
    for report in sorted(radar_reports, key=lambda r: r["generated_at"]):
        if datetime.fromisoformat(report["generated_at"]).date() > last:
            continue
        for entries in report.get("entries", {}).values():
            for e in entries:
                details[entry_key(e["technology_name"], e["vendor"])] = {
                    "excerpt": _excerpt(e.get("summary")), "source_domains": set(), "urls": []}

    competitor = []
    for report in competitor_reports:
        for company in report.get("companies", []):
            for s in company.get("signals", []):
                competitor.append({
                    "id": _preview_id("competitor", company["name"], s.get("url"), s["title"]),
                    "company_name": company["name"], "signal_type": s["signal_type"], "title": s["title"],
                    "summary": s.get("summary"), "url": s.get("url"),
                    "signal_date": datetime.fromisoformat(s["signal_date"]), "impact_level": s.get("impact_level"),
                })
    return history, details, competitor


async def run_digest(session, month: str, upload: bool = True) -> dict:
    """Lambda entry point: build the digest from the database and store JSON + HTML on S3."""
    from aiplatform.storage.s3 import S3Client

    history, details, competitor = await load_from_db(session, month)
    digest = build_digest(month, history, details, competitor, source="database")
    if upload:
        json_key, html_key = digest_keys(month)
        s3 = S3Client()
        await s3.upload(json_key, json.dumps(digest, indent=2, ensure_ascii=False, default=str).encode(),
                        "application/json")
        await s3.upload(html_key, render_html(digest).encode(), "text/html; charset=utf-8")
        digest["s3_keys"] = [json_key, html_key]
    return digest
