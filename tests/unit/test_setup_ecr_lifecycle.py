"""ECR lifecycle rule and its guard for images Lambda functions still run on (scripts/setup_ecr_lifecycle.py)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))

import setup_ecr_lifecycle as lc  # noqa: E402


def test_rules_keep_deploy_images_by_count_and_others_by_age():
    rules = {r["rulePriority"]: r for r in lc.lifecycle_policy()["rules"]}
    assert sorted(rules) == [1, 2, 3]
    keep = rules[1]["selection"]
    assert keep["tagPatternList"] == ["lambda-*"]
    assert (keep["countType"], keep["countNumber"]) == ("imageCountMoreThan", 5)
    assert (rules[2]["selection"]["tagStatus"], rules[2]["selection"]["countNumber"]) == ("untagged", 7)
    # ECR requires the 'any' rule to have the lowest priority (highest number)
    assert rules[3]["selection"]["tagStatus"] == "any"
    assert all(r["action"] == {"type": "expire"} for r in rules.values())


def test_digest_of_pinned_and_tag_only_uris():
    assert lc.digest_of("repo.example/ai-platform-rag-demo@sha256:abc") == "sha256:abc"
    assert lc.digest_of("repo.example/ai-platform-rag-demo:lambda") == ""


def test_guard_blocks_when_an_image_in_use_would_expire():
    expiring = [
        {"imageDigest": "sha256:" + "a" * 64, "imageTags": ["lambda-202609261438"]},
        {"imageDigest": "sha256:" + "b" * 64},
    ]
    in_use = {"sha256:" + "a" * 64: ["ai-platform-cleanup"], "sha256:" + "c" * 64: ["ai-platform-radar-pipeline"]}
    hits = lc.blocked(expiring, in_use)
    assert len(hits) == 1
    assert hits[0].startswith("ai-platform-cleanup runs on sha256:aaaa")
    assert "lambda-202609261438" in hits[0]


def test_guard_passes_when_no_image_in_use_expires():
    expiring = [{"imageDigest": "sha256:" + "b" * 64, "imageTags": []}]
    assert lc.blocked(expiring, {"sha256:" + "c" * 64: ["ai-platform-rag-demo"]}) == []
