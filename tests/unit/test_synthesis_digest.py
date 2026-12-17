"""Monthly signal digest: what counts as a radar event, which competitor signals are kept."""

from datetime import UTC, date, datetime

from aiplatform.agents.synthesis_digest import (
    build_digest,
    competitor_items,
    digest_keys,
    month_bounds,
    previous_month,
    radar_events,
    render_html,
)


def _h(name, vendor, run_date, category, signals=1, id_=None):
    return {"id": id_ or f"{name}-{run_date}", "run_date": run_date, "technology_name": name,
            "vendor": vendor, "category": category, "signal_count": signals}


RUNS = [date(2026, 10, 26), date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16), date(2026, 12, 7)]


def _filler():
    # an untracked entry present in every run, so every run date exists
    return [_h("Lakebase", "Databricks", d, "Trial") for d in RUNS]


def test_month_helpers():
    assert month_bounds("2026-11") == (date(2026, 11, 1), date(2026, 11, 30))
    assert month_bounds("2026-12") == (date(2026, 12, 1), date(2026, 12, 31))
    assert previous_month(date(2027, 1, 2)) == "2026-12"
    assert digest_keys("2026-11") == ("synthesis/digest/2026/11/digest_202611.json",
                                      "synthesis/digest/2026/11/digest_202611.html")


def test_new_entry_of_a_tracked_company_is_an_event():
    history = _filler() + [_h("Amazon S3 Vectors", "Amazon Web Services", date(2026, 11, 9), "Trial", id_="r1")]
    events, _ = radar_events(history, "2026-11")
    assert [(e["company"], e["kind"], e["record_id"], e["title"]) for e in events] == [
        ("AWS", "new", "r1", "Amazon S3 Vectors: new in Trial")]


def test_spelling_variant_is_not_new():
    history = _filler() + [
        _h("GPT-6.2 Astra", "OpenAI", date(2026, 10, 26), "Trial"),
        _h("GPT 6.2 Astra", "OpenAI", date(2026, 11, 2), "Trial"),
    ]
    events, _ = radar_events(history, "2026-11")
    assert events == []


def test_move_counts_only_if_it_holds_in_the_next_run():
    held = _filler() + [_h("Claude Code", "Anthropic", d, c) for d, c in
                        zip(RUNS, ["Assess", "Assess", "Trial", "Trial", "Trial"], strict=True)]
    events, _ = radar_events(held, "2026-11")
    assert [(e["kind"], e["title"]) for e in events] == [("move", "Claude Code: Assess → Trial")]

    reversed_ = _filler() + [_h("Claude", "Anthropic", d, c) for d, c in
                             zip(RUNS, ["Trial", "Adopt", "Trial", "Trial", "Trial"], strict=True)]
    events, skipped = radar_events(reversed_, "2026-11")
    # Trial -> Adopt for one run -> Trial: the entry never left Trial, so nothing moved
    assert events == []
    assert skipped["move_reversed"] == 1


def test_move_in_the_newest_run_is_unconfirmed():
    history = _filler() + [_h("Fable 5", "Anthropic", d, c) for d, c in
                           zip(RUNS[:4], ["Trial", "Trial", "Trial", "Assess"], strict=True)]
    history = [h for h in history if h["run_date"] <= date(2026, 11, 16)]
    events, skipped = radar_events(history, "2026-11")
    assert events == [] and skipped["move_unconfirmed"] == 1


def test_generic_and_untracked_entries_are_left_out():
    history = _filler() + [
        _h("Artificial Intelligence", "OpenAI", date(2026, 11, 2), "Adopt"),
        _h("Lakebase Search", "Databricks", date(2026, 11, 2), "Trial"),
    ]
    events, skipped = radar_events(history, "2026-11")
    assert events == [] and skipped["generic"] == 1


def test_first_run_ever_is_not_counted_as_new():
    history = [_h("Amazon S3", "AWS", date(2026, 11, 2), "Adopt"), _h("Amazon S3", "AWS", date(2026, 11, 9), "Adopt")]
    assert radar_events(history, "2026-11")[0] == []


def test_joint_vendor_gives_one_event_per_company():
    history = _filler() + [_h("post-quantum cryptography", "OpenAI and Anthropic", date(2026, 11, 9), "Trial")]
    events, _ = radar_events(history, "2026-11")
    assert sorted(e["company"] for e in events) == ["Anthropic", "OpenAI"]


def _s(id_, company, title, day, type_="product_announcement", url=None, impact="High"):
    return {"id": id_, "company_name": company, "signal_type": type_, "title": title, "summary": "s",
            "url": url, "signal_date": datetime(2026, 11, day, tzinfo=UTC), "impact_level": impact}


def test_competitor_signals_are_deduplicated_and_empty_pricing_left_out():
    items, excluded = competitor_items([
        _s("c1", "OpenAI", "GPT-6.2 launch", 3, url="https://openai.com/a"),
        _s("c2", "OpenAI", "GPT-6.2 Launch", 10, url="https://openai.com/a"),
        _s("c3", "OpenAI", "OpenAI pricing page updated", 4, type_="pricing_change"),
        _s("c4", "Databricks", "not tracked", 4),
    ], "2026-11")
    assert [i["record_id"] for i in items] == ["c1"]
    assert excluded == {"duplicate": 1, "pricing_page_updated": 1}


def test_competitor_signals_sorted_by_impact():
    items, _ = competitor_items([_s("low", "AWS", "a", 1, impact="Low"), _s("high", "AWS", "b", 20)], "2026-11")
    assert [i["record_id"] for i in items] == ["high", "low"]


def test_build_digest_flags_companies_in_both_domains_and_renders():
    history = _filler() + [_h("Amazon S3 Vectors", "AWS", date(2026, 11, 9), "Trial", id_="r1")]
    digest = build_digest("2026-11", history, {}, [_s("c1", "AWS", "S3 Vectors <GA>", 10), _s("c2", "Google", "x", 3)],
                          source="test")
    by = {c["company"]: c for c in digest["companies"]}
    assert by["AWS"]["both_domains"] and not by["Google"]["both_domains"]
    assert digest["coverage"]["companies_in_both_domains"] == 1
    page = render_html(digest)
    assert "S3 Vectors &lt;GA&gt;" in page and "<GA>" not in page  # escaped
