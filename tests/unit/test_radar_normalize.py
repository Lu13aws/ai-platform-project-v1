"""Radar normalization: spelling variants match, vendors get one name, generic entries go."""

import asyncio
from types import SimpleNamespace

import pytest
from aiplatform.agents.analyzer import AnalyzerAgent
from aiplatform.agents.radar_normalize import (
    canonical_vendor,
    entry_key,
    is_generic,
    plan_normalization,
    technology_key,
)

# --- canonical_vendor --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        # every AWS spelling seen in the radar report of 2026-12-14
        ("Amazon Web Services", "AWS"),
        ("Amazon Web Services (AWS)", "AWS"),
        ("Amazon", "AWS"),
        ("AWS", "AWS"),
        ("Amazon EKS, AWS", "AWS"),
        ("Databricks, Inc.", "Databricks"),
        ("Anthropic, PBC", "Anthropic"),
        ("Nvidia Corporation", "NVIDIA"),
        ("  openai ", "OpenAI"),
        ("Simon Willison", "Simon Willison"),  # unknown vendors keep their spelling
    ],
)
def test_vendor_spellings_collapse_to_one_name(raw, expected):
    assert canonical_vendor(raw) == expected


@pytest.mark.parametrize("raw", ["N/A", "Not specified", "not specified", "Various", "", None])
def test_placeholder_vendors_become_unknown(raw):
    assert canonical_vendor(raw) == "Unknown"


# --- technology_key ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("GPT-6.2 Astra", "GPT 6.2 Astra"),
        ("Amazon ECS Service Auto Scaling", "Amazon ECS service auto scaling"),
        ("Model Hardware Standard (MHS)", "Model Hardware Standard"),
        ("datasette-agent", "Datasette Agent"),
        ("Amazon Ergo", "AWS Ergo"),
        ("Databricks Genie", "Genie"),
        ("Amazon CloudWatch Omni", "CloudWatch Omni"),
    ],
)
def test_spelling_variants_share_a_key(a, b):
    assert technology_key(a) == technology_key(b)


@pytest.mark.parametrize(
    ("a", "b"),
    [
        ("GPT-6.2 Astra", "GPT-6.2 Sol"),
        ("Apache Spark 4.2", "Apache Spark 4.3"),
        ("Amazon S3", "Amazon S3 Vectors"),
    ],
)
def test_different_technologies_keep_different_keys(a, b):
    assert technology_key(a) != technology_key(b)


def test_same_technology_by_two_tracked_companies_stays_two_entries():
    # "post-quantum cryptography" by Anthropic and by OpenAI are two observations, not a duplicate
    assert entry_key("post-quantum cryptography", "Anthropic") != entry_key("post-quantum cryptography", "OpenAI")


# --- is_generic --------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "vendor"),
    [
        ("Artificial Intelligence (AI)", "Databricks"),
        ("AI", "N/A"),
        ("Generative AI", "Linux Foundation"),
        ("AI in finance", "Databricks"),
        ("AWS Cloud Services", "Amazon Web Services"),
        ("Class A common stock", "Anthropic, PBC"),
        ("Initial Public Offering (IPO)", "Anthropic"),
        ("open-weights models", "Anthropic"),
        ("Databricks", "Databricks, Inc."),
        ("Amazon Web Services (AWS)", "Amazon"),
        ("Nvidia", "Nvidia Corporation"),
    ],
)
def test_generic_names_are_not_technologies(name, vendor):
    assert is_generic(name, vendor)


@pytest.mark.parametrize(
    ("name", "vendor"),
    [
        ("Amazon S3 Vectors", "AWS"),
        ("Claude Code", "Anthropic"),
        ("AI for Science", "Anthropic"),  # a named programme, not the field
        ("groundcover", "Groundcover"),   # small company, product carries its name
        ("OpenAlex", "OpenAlex"),
        ("Kubernetes", "Unknown"),
    ],
)
def test_specific_names_are_kept(name, vendor):
    assert not is_generic(name, vendor)


# --- plan_normalization ------------------------------------------------------------------------


def _e(name, vendor, signals=1, updated="2026-12-01"):
    return {"technology_name": name, "vendor": vendor, "signal_count": signals, "last_updated_at": updated}


def test_plan_merges_variants_into_the_entry_with_most_signals():
    plan = plan_normalization([
        _e("AWS Builder Center", "Amazon Web Services", 1),
        _e("AWS Builder Center", "Amazon Web Services (AWS)", 3),
    ])
    assert len(plan.merges) == 1
    m = plan.merges[0]
    assert m.survivor == ("AWS Builder Center", "Amazon Web Services (AWS)")
    assert m.target == ("AWS Builder Center", "AWS")
    assert m.absorbed == [("AWS Builder Center", "Amazon Web Services")]


def test_plan_tie_keeps_the_newest_entry():
    plan = plan_normalization([_e("GPT-6.2 Astra", "OpenAI", 1, "2026-11-01"), _e("GPT 6.2 Astra", "OpenAI", 1, "2026-12-01")])
    assert plan.merges[0].survivor == ("GPT 6.2 Astra", "OpenAI")


def test_plan_renames_single_entries_and_lists_generic_ones():
    plan = plan_normalization([
        _e("AWS Glue 6.0", "Amazon Web Services"),
        _e("Claude Code", "Anthropic"),
        _e("Artificial Intelligence", "OpenAI"),
    ])
    assert plan.renames == [(("AWS Glue 6.0", "Amazon Web Services"), ("AWS Glue 6.0", "AWS"))]
    assert plan.generic == [("Artificial Intelligence", "OpenAI")]
    assert plan.merges == []


def test_plan_of_clean_entries_is_empty():
    plan = plan_normalization([_e("Claude Code", "Anthropic"), _e("Amazon S3 Vectors", "AWS")])
    assert plan.as_dict()["merge_groups"] == plan.as_dict()["vendor_renames"] == plan.as_dict()["generic_entries"] == 0


# --- AnalyzerAgent uses the existing entry's names -------------------------------------------


def test_analyzer_joins_a_new_spelling_to_the_existing_entry():
    agent = AnalyzerAgent()
    existing = SimpleNamespace(technology_name="GPT 6.2 Astra", vendor="OpenAI")
    agent._entries = {entry_key(existing.technology_name, existing.vendor): existing}

    assert agent._resolve_names({"technology_name": "GPT-6.2 Astra", "vendor": "OpenAI"}) == ("GPT 6.2 Astra", "OpenAI")
    # works before the clean-up as well: the stored entry still has the old vendor spelling
    old = SimpleNamespace(technology_name="Amazon Bedrock", vendor="Amazon Web Services")
    agent._entries[entry_key(old.technology_name, old.vendor)] = old
    assert agent._resolve_names({"technology_name": "Amazon Bedrock", "vendor": "AWS"}) == ("Amazon Bedrock", "Amazon Web Services")


def test_analyzer_gives_new_entries_the_canonical_vendor():
    agent = AnalyzerAgent()
    agent._entries = {}
    assert agent._resolve_names({"technology_name": "AWS Nitro Sandboxes", "vendor": "Amazon Web Services (AWS)"}) == (
        "AWS Nitro Sandboxes", "AWS")
    assert agent._resolve_names({"technology_name": "Kane CLI", "vendor": "N/A"}) == ("Kane CLI", "Unknown")


def test_analyzer_counts_generic_classifications_as_irrelevant():
    article = SimpleNamespace(id="a1", url="https://example.com/x", title="t", content="c", source_id=None,
                              fetched_at=None, processed_at=None)

    class _Scalars:
        def __init__(self, rows):
            self._rows = rows

        def all(self):
            return self._rows

    class _Session:
        def __init__(self):
            self.added = []
            self.calls = 0

        async def scalars(self, _stmt):
            self.calls += 1
            return _Scalars([article] if self.calls == 1 else [])

        def add(self, obj):
            self.added.append(obj)

    agent = AnalyzerAgent()

    async def fake_classify(_provider, _article):
        return {"technology_name": "Artificial Intelligence", "vendor": "OpenAI", "category": "Adopt",
                "is_relevant": True}

    agent._classify = fake_classify
    import aiplatform.agents.analyzer as analyzer_module
    original = analyzer_module.get_llm_provider
    analyzer_module.get_llm_provider = lambda: None
    try:
        session = _Session()
        result = asyncio.run(agent.run(session))
    finally:
        analyzer_module.get_llm_provider = original
    assert result.articles_irrelevant == 1
    assert result.signals_created == 0
    assert session.added == []
