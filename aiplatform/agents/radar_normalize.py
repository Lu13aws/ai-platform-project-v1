"""
Radar normalization: one name per technology, one name per vendor, no generic entries.

The AnalyzerAgent takes technology and vendor names from an LLM, one article at a time. The same
product then appears under several spellings ("GPT-6.2 Astra" / "GPT 6.2 Astra", vendor "AWS" /
"Amazon Web Services (AWS)"), and each spelling becomes its own radar entry with its own votes.
Entries also appear for things that are not technologies ("Artificial Intelligence",
"Class A common stock").

Deterministic on purpose (no LLM): the same input always gives the same key, and every rule is
visible here and covered by tests/unit/test_radar_normalize.py.

  canonical_vendor()  - one spelling per vendor; placeholders ("N/A", "Not specified") -> "Unknown"
  technology_key()    - matching key: case, hyphens, brackets and the vendor's own prefix ignored
  is_generic()        - names that describe a field, not a technology; company events
  plan_normalization()- which existing entries merge, which get a new vendor spelling, which go
  apply_normalization() - the radar Lambda action {"action": "normalize_entries"}, dry run by default
"""

import re
from collections import defaultdict
from dataclasses import dataclass, field

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

UNKNOWN_VENDOR = "Unknown"

# Normalized spelling -> canonical vendor. Keys: lower case, legal suffix removed.
_VENDOR_ALIASES = {
    "aws": "AWS",
    "amazon": "AWS",
    "amazon web services": "AWS",
    "amazon web services (aws)": "AWS",
    "amazon eks": "AWS",
    "amazon eks, aws": "AWS",
    "databricks": "Databricks",
    "anthropic": "Anthropic",
    "openai": "OpenAI",
    "google": "Google",
    "google cloud": "Google",
    "google deepmind": "Google",
    "microsoft": "Microsoft",
    "microsoft azure": "Microsoft",
    "mistral": "Mistral AI",
    "mistral ai": "Mistral AI",
    "nvidia": "NVIDIA",
    "agentic ai foundation (aaif)": "Agentic AI Foundation",
}

_PLATFORM_VENDORS = {"AWS", "Anthropic", "Databricks", "Google", "Microsoft", "Mistral AI", "NVIDIA", "OpenAI"}

_PLACEHOLDER_VENDORS ={"", "n/a", "na", "none", "unknown", "not specified", "unspecified", "various", "multiple"}

_SUFFIX_RE = re.compile(r",?\s+(inc|pbc|llc|ltd|gmbh|corp|corporation)\.?$", re.IGNORECASE)

# A product name often carries its vendor in front ("Amazon Bedrock", "Databricks Genie");
# the LLM sometimes keeps it and sometimes not.
_VENDOR_PREFIX_RE = re.compile(r"^(amazon|aws|databricks|google|microsoft|azure|openai|anthropic)\s+")

# Names that describe a field, a market or a company event rather than a technology one could adopt.
# Compared after technology_key(), so spelling variants are covered.
_GENERIC_KEYS = {
    "ai", "llm", "llms", "generative ai", "artificial intelligence", "machine learning",
    "ai agents", "ai models", "ai research", "ai platform", "ai workloads", "ai assistant",
    "ai agents with llm capabilities", "ai model training", "ai and machine learning services",
    "ai infrastructure strategies", "ai transformation", "ai partnerships", "ai chips",
    "ai data centers", "ai governance", "ai safety and security", "ai hallucinations",
    "ai ethics and governance", "ai alignment and risk assessment", "alignment and security efforts",
    "ai in healthcare", "ai in finance", "ai in financial services", "ai in business applications",
    "ai in data analytics", "ai in security operations", "ai assisted coding",
    "ai assisted software development", "ai assisted writing", "ai coding agent", "ai coding agents",
    "ai coding tools", "coding agents", "enterprise ai", "enterprise ai training", "shadow ai",
    "cloud services", "cloud data centers", "serverless architecture", "serverless compute",
    "semiconductors", "nvidia chips", "open weight ai models", "open weight models",
    "open weights models", "data transformation", "data pipeline architecture",
    "modern data platform", "first party data", "system optimization", "anomaly detection",
    "demand forecasting", "voice agents", "tool calling", "agentic workflows", "mobile ai gadgets",
    "robotics hardware and software technologies", "data center operations",
    "secure remote work solutions", "streamed tech conferences", "independent evaluators",
    "scientific discovery initiatives", "support for scientists", "public benefit investment",
    # company events, not technologies
    "class a common stock", "initial public offering", "ipo", "stock", "funding",
}


def _strip_suffix(name: str) -> str:
    return _SUFFIX_RE.sub("", name.strip()).strip(" .")


def canonical_vendor(raw: str | None) -> str:
    """One spelling per vendor. Unknown vendors keep their own spelling, minus a legal suffix."""
    name = re.sub(r"\s+", " ", _strip_suffix(raw or ""))
    key = name.lower()
    if key in _PLACEHOLDER_VENDORS:
        return UNKNOWN_VENDOR
    return _VENDOR_ALIASES.get(key, name)


def technology_key(name: str | None) -> str:
    """Key under which two spellings of the same technology match.

    "GPT-6.2 Astra" == "GPT 6.2 Astra", "Amazon Bedrock" == "Bedrock",
    "Model Hardware Standard (MHS)" == "Model Hardware Standard", "datasette-agent" == "Datasette Agent".
    """
    key = (name or "").lower()
    key = re.sub(r"\(.*?\)", " ", key)
    key = re.sub(r"[^a-z0-9.]+", " ", key).strip(" .")
    key = _VENDOR_PREFIX_RE.sub("", key)
    return " ".join(key.split())


def entry_key(technology_name: str | None, vendor: str | None) -> tuple[str, str]:
    return technology_key(technology_name), canonical_vendor(vendor).lower()


def is_generic(technology_name: str | None, vendor: str | None = None) -> bool:
    """True for names that are not a technology: a whole field, a company event, or the vendor itself."""
    key = technology_key(technology_name)
    if not key or key in _GENERIC_KEYS:
        return True
    # "Databricks" by Databricks, "Amazon Web Services (AWS)" by AWS: company news, not a technology.
    # Only for the platform vendors: a small company's product often has the company's name
    # (groundcover, OpenAlex), and that is a real entry.
    name_as_vendor = canonical_vendor(technology_name)
    return name_as_vendor in _PLATFORM_VENDORS and name_as_vendor == canonical_vendor(vendor)


# ------------------------------------------------------------------
# Clean-up of existing entries
# ------------------------------------------------------------------


@dataclass
class Merge:
    survivor: tuple[str, str]          # (technology_name, vendor) as stored today
    target: tuple[str, str]            # survivor's names after the clean-up
    absorbed: list[tuple[str, str]]    # entries folded into the survivor and deleted


@dataclass
class NormalizationPlan:
    merges: list[Merge] = field(default_factory=list)
    renames: list[tuple[tuple[str, str], tuple[str, str]]] = field(default_factory=list)
    generic: list[tuple[str, str]] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "merge_groups": len(self.merges),
            "entries_absorbed": sum(len(m.absorbed) for m in self.merges),
            "vendor_renames": len(self.renames),
            "generic_entries": len(self.generic),
            "merges": [
                {"keep": f"{m.target[0]} [{m.target[1]}]",
                 "absorb": [f"{t} [{v}]" for t, v in m.absorbed]}
                for m in self.merges
            ],
            "renames": [f"{o[0]} [{o[1]}] -> [{n[1]}]" for o, n in self.renames],
            "generic": [f"{t} [{v}]" for t, v in self.generic],
        }


def plan_normalization(entries: list[dict]) -> NormalizationPlan:
    """Decide the clean-up for entries given as dicts with technology_name, vendor, signal_count,
    last_updated_at. Pure function: nothing is written here.

    Generic entries are removed. Of several spellings of one technology the entry with the most
    signals stays (newest on a tie), keeps its name and category, and takes the canonical vendor.
    """
    plan = NormalizationPlan()
    groups: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for e in entries:
        if is_generic(e["technology_name"], e["vendor"]):
            plan.generic.append((e["technology_name"], e["vendor"]))
        else:
            groups[entry_key(e["technology_name"], e["vendor"])].append(e)

    for group in groups.values():
        group.sort(key=lambda e: (e.get("signal_count") or 0, str(e.get("last_updated_at") or "")), reverse=True)
        survivor = group[0]
        current = (survivor["technology_name"], survivor["vendor"])
        target = (survivor["technology_name"], canonical_vendor(survivor["vendor"]))
        if len(group) > 1:
            plan.merges.append(Merge(current, target, [(e["technology_name"], e["vendor"]) for e in group[1:]]))
        elif target != current:
            plan.renames.append((current, target))
    plan.merges.sort(key=lambda m: m.target)
    plan.renames.sort()
    plan.generic.sort()
    return plan


async def apply_normalization(session: AsyncSession, dry_run: bool = True) -> dict:
    """Radar Lambda action: clean up radar_entries and point their signals at the surviving names.

    radar_entry_history is left as it was recorded; readers match it with entry_key().
    """
    from aiplatform.storage.radar_models import RadarEntry, RadarSignal

    rows = (await session.scalars(select(RadarEntry))).all()
    by_names = {(r.technology_name, r.vendor): r for r in rows}
    plan = plan_normalization([
        {"technology_name": r.technology_name, "vendor": r.vendor,
         "signal_count": r.signal_count, "last_updated_at": r.last_updated_at}
        for r in rows
    ])
    summary = {"dry_run": dry_run, "entries_before": len(rows), **plan.as_dict()}
    if dry_run:
        return summary

    async def repoint_signals(old: tuple[str, str], new: tuple[str, str]) -> None:
        await session.execute(
            update(RadarSignal)
            .where(RadarSignal.technology_name == old[0], RadarSignal.vendor == old[1])
            .values(technology_name=new[0], vendor=new[1])
        )

    for tech, vendor in plan.generic:
        await session.delete(by_names[(tech, vendor)])
    for m in plan.merges:
        survivor = by_names[m.survivor]
        for names in m.absorbed:
            survivor.signal_count += by_names[names].signal_count or 0
            await session.delete(by_names[names])
    await session.flush()  # absorbed rows must be gone before the survivor takes the canonical vendor

    for m in plan.merges:
        survivor = by_names[m.survivor]
        survivor.vendor = m.target[1]
        for names in [m.survivor, *m.absorbed]:
            await repoint_signals(names, m.target)
    for old, new in plan.renames:
        by_names[old].vendor = new[1]
        await repoint_signals(old, new)

    summary["entries_after"] = len(rows) - len(plan.generic) - summary["entries_absorbed"]
    print(f"  [normalize] {summary['entries_before']} -> {summary['entries_after']} entries")
    return summary
