"""SynthesisAgent: the deterministic rules and the verifier gate, with fake LLM providers."""

import asyncio
import json

from aiplatform.agents.synthesis_agent import SynthesisAgent, draft_key, topic_words
from aiplatform.llm.base import LLMProviderName, LLMResponse


class FakeProvider:
    def __init__(self, reply: dict, name=LLMProviderName.ANTHROPIC, fail: bool = False):
        self.reply, self.provider_name, self.fail = reply, name, fail
        self.prompts: list[str] = []

    async def complete(self, messages, **_kwargs):
        self.prompts.append(messages[0].content)
        if self.fail:
            raise RuntimeError("boom")
        return LLMResponse(content=json.dumps(self.reply), model="fake-model", input_tokens=10, output_tokens=5,
                           provider=self.provider_name)


def _radar(rid, company, technology, date="2026-11-23", domains=()):
    return {"domain": "technology_radar", "record_id": rid, "company": company, "date": date, "kind": "new",
            "technology": technology, "category": "Trial", "previous_category": None,
            "title": f"{technology}: new in Trial", "excerpt": f"{technology} radar text",
            "source_domains": list(domains), "url": None}


def _comp(rid, company, title, date="2026-11-16", url="https://blog.google/x"):
    return {"domain": "competitor_radar", "record_id": rid, "company": company, "date": date,
            "signal_type": "product_announcement", "impact": "High", "title": title, "excerpt": f"{title} text",
            "url": url}


def _digest(companies):
    return {
        "period": {"month": "2026-11", "from": "2026-11-01", "to": "2026-11-30"},
        "source": "test",
        "coverage": {"radar_new": 1, "radar_moves": 0, "competitor_signals": 2, "excluded": {}},
        "companies": [{"company": name, "both_domains": bool(r and c), "radar": r, "competitor": c}
                      for name, r, c in companies],
    }


DIGEST = _digest([
    ("Google", [_radar("r-g", "Google", "Gemini 4 Hydrogen", domains=["simonwillison.net"])],
     [_comp("c-g", "Google", "Google Search gets a major upgrade with Gemini 4 Hydrogen")]),
    ("OpenAI", [_radar("r-o", "OpenAI", "GPT-6.2 Astra")],
     [_comp("c-o", "OpenAI", "OpenAI raises less than half of $30B target", url="https://news.example/o")]),
])


def _insight(company, refs_r, refs_c, **extra):
    return {"company": company, "headline": f"{company} headline", "summary": "Two records about it.",
            "radar_refs": refs_r, "competitor_refs": refs_c, "same_announcement": False, **extra}


def _run(generator_reply, verifier_reply=None, digest=DIGEST, verifier=None):
    gen = FakeProvider(generator_reply, name=LLMProviderName.OPENAI)
    ver = verifier or FakeProvider(verifier_reply or {"verdicts": []})
    agent = SynthesisAgent(generator=gen, verifier=ver)
    return asyncio.run(agent.run(digest)), gen, ver


def test_topic_words_ignore_family_names_and_filler():
    assert topic_words("Gemini 4 Hydrogen") == {"hydrogen"}
    assert topic_words("GPT-6.2 Astra") == {"gpt-6.2", "astra"}
    assert topic_words("Amazon Bedrock AgentCore") == {"bedrock", "agentcore"}
    assert topic_words("Claude Model 4") == set()


def test_supported_insight_with_both_radars_passes_with_frozen_citations():
    report, gen, _ = _run({"insights": [_insight("Google", ["R1"], ["C1"])]},
                          {"verdicts": [{"id": "ins-1", "verdict": "supported", "reason": "ok"}]})
    assert [i["company"] for i in report["insights"]] == ["Google"]
    ins = report["insights"][0]
    assert {c["record_id"] for c in ins["citations"]} == {"r-g", "c-g"}
    assert ins["verification"]["rules_passed"] is True
    assert ins["verification"]["verifier"]["verdict"] == "supported"
    assert ins["verification"]["human_review"] is None
    assert report["published_at"] is None and report["withheld_count"] == 0
    assert report["run"]["llm_calls"] == 2
    # the generator sees references, never record IDs
    assert "r-g" not in gen.prompts[0] and "R1 |" in gen.prompts[0]


def test_no_shared_topic_is_withheld_without_asking_the_verifier():
    report, _, ver = _run({"insights": [_insight("OpenAI", ["R2"], ["C2"])]})
    assert report["insights"] == []
    assert "radar and competitor records share no topic" in report["withheld"][0]["verification"]["rule_failures"]
    assert ver.prompts == []  # nothing passed the rules, so no verifier call
    assert report["run"]["llm_calls"] == 1


def test_unknown_or_foreign_references_fail():
    report, _, _ = _run({"insights": [_insight("Google", ["R9"], ["C1"]), _insight("Google", ["R1"], ["C2"])]})
    failures = [w["verification"]["rule_failures"] for w in report["withheld"]]
    assert "unknown reference R9" in failures[0]
    assert "C2 belongs to OpenAI, not Google" in failures[1]


def test_one_radar_only_and_advice_and_same_announcement_fail():
    report, _, _ = _run({"insights": [
        _insight("Google", ["R1"], []),
        _insight("Google", ["R1"], ["C1"], summary="Teams should adopt Gemini 4 Hydrogen now."),
        _insight("Google", ["R1"], ["C1"], same_announcement=True),
    ]})
    failures = [w["verification"]["rule_failures"] for w in report["withheld"]]
    assert "does not cite both radars" in failures[0]
    assert "gives advice" in failures[1]
    assert "restates one announcement (generator)" in failures[2]


def test_same_source_domain_in_both_radars_fails():
    digest = _digest([("Google", [_radar("r", "Google", "Gemini 4 Hydrogen", domains=["blog.google"])],
                       [_comp("c", "Google", "Gemini 4 Hydrogen launch")])])
    report, _, _ = _run({"insights": [_insight("Google", ["R1"], ["C1"])]}, digest=digest)
    assert "same source in both radars" in report["withheld"][0]["verification"]["rule_failures"]


def test_verifier_rejection_or_failure_withholds():
    report, _, _ = _run({"insights": [_insight("Google", ["R1"], ["C1"])]},
                        {"verdicts": [{"id": "ins-1", "verdict": "not_supported", "reason": "adds facts"}]})
    assert report["insights"] == [] and report["withheld_count"] == 1
    assert report["empty_reason"] == "No connection passed verification this month."

    failing = FakeProvider({}, fail=True)
    report, _, _ = _run({"insights": [_insight("Google", ["R1"], ["C1"])]}, verifier=failing)
    v = report["withheld"][0]["verification"]["verifier"]
    assert v["verdict"] == "not_supported" and "verifier failed" in v["reason"]


def test_missing_verdict_counts_as_not_supported():
    report, _, _ = _run({"insights": [_insight("Google", ["R1"], ["C1"])]}, {"verdicts": []})
    assert report["insights"] == []


def test_no_company_in_both_radars_makes_no_llm_call():
    digest = _digest([("Google", [], [_comp("c", "Google", "x")])])
    report, gen, ver = _run({"insights": []}, digest=digest)
    assert gen.prompts == [] and ver.prompts == []
    assert report["empty_reason"] == "No company had records in both radars this month."
    assert report["run"]["llm_calls"] == 0


def test_draft_key_is_never_a_public_path():
    assert draft_key("2026-11") == "synthesis/drafts/2026/11/synthesis_202611.json"
    assert "/reports/" not in draft_key("2026-11")


# --- Lambda handler: input checks happen before any database or LLM work ------------------------


def test_handler_rejects_unknown_action_and_bad_month():
    from apps.synthesis_pipeline.lambda_handler import handler

    assert handler({"action": "publish"}, None)["status"] == "error"
    assert "YYYY-MM" in handler({"action": "digest", "month": "11/2026"}, None)["error"]
