"""
ECR lifecycle rule for the shared Lambda image repository ai-platform-rag-demo.

Every deploy pushes a new image of about 450 MB and nothing was ever deleted. The rule:

  1. keep the 5 newest images tagged lambda-* (deploy images; rollback depth 4)
  2. delete untagged images 7 days after the push
  3. delete every other image (test builds) 30 days after the push

ECR applies the rule once a day by itself. An image matched by rule 1 is never expired by rules 2
or 3, so an old lambda-* image goes only through the count in rule 1.

The rule knows nothing about Lambda. An image a function still runs on can fall out of the newest 5
when other functions are redeployed after it. So this script asks ECR for a preview of what the rule
would expire and refuses to apply it while any function's image is on that list. Run it with
--dry-run after a deploy that leaves a function on an older image.

Cost: ECR storage about 0.10 USD per GB-month; the rule takes 8 GB (Dec 2026) down to about 2.7 GB.

Usage (from the repository root):
    uv run python scripts/setup_ecr_lifecycle.py --dry-run   # preview and check, change nothing
    uv run python scripts/setup_ecr_lifecycle.py             # check, then put the rule
"""

import argparse
import contextlib
import json
import sys
import time

import boto3

REGION = "eu-central-1"
REPOSITORY = "ai-platform-rag-demo"
KEEP_DEPLOY_IMAGES = 5
UNTAGGED_DAYS = 7
OTHER_DAYS = 30


def lifecycle_policy() -> dict:
    return {
        "rules": [
            {
                "rulePriority": 1,
                "description": f"keep the {KEEP_DEPLOY_IMAGES} newest deploy images (lambda-*)",
                "selection": {
                    "tagStatus": "tagged",
                    "tagPatternList": ["lambda-*"],
                    "countType": "imageCountMoreThan",
                    "countNumber": KEEP_DEPLOY_IMAGES,
                },
                "action": {"type": "expire"},
            },
            {
                "rulePriority": 2,
                "description": f"delete untagged images after {UNTAGGED_DAYS} days",
                "selection": {
                    "tagStatus": "untagged",
                    "countType": "sinceImagePushed",
                    "countUnit": "days",
                    "countNumber": UNTAGGED_DAYS,
                },
                "action": {"type": "expire"},
            },
            {
                "rulePriority": 3,
                "description": f"delete other images (test builds) after {OTHER_DAYS} days",
                "selection": {
                    "tagStatus": "any",
                    "countType": "sinceImagePushed",
                    "countUnit": "days",
                    "countNumber": OTHER_DAYS,
                },
                "action": {"type": "expire"},
            },
        ]
    }


def digest_of(image_uri: str) -> str:
    """sha256:... from an image URI pinned by digest; '' for a tag-only URI."""
    return image_uri.split("@", 1)[1] if "@" in image_uri else ""


def blocked(expiring: list[dict], in_use: dict[str, list[str]]) -> list[str]:
    """Functions whose image is on the expiry list. in_use maps digest -> function names."""
    hits = []
    for image in expiring:
        for fn in in_use.get(image["imageDigest"], []):
            hits.append(f"{fn} runs on {image['imageDigest'][:19]} ({','.join(image.get('imageTags', [])) or 'untagged'})")
    return sorted(hits)


def images_in_use(lmb) -> tuple[dict[str, list[str]], list[str]]:
    """Digest -> functions for every image function of this repository; plus functions not pinned."""
    in_use: dict[str, list[str]] = {}
    unpinned = []
    for page in lmb.get_paginator("list_functions").paginate():
        for fn in page["Functions"]:
            if fn.get("PackageType") != "Image":
                continue
            code = lmb.get_function(FunctionName=fn["FunctionName"])["Code"]
            uri = code.get("ResolvedImageUri") or code.get("ImageUri", "")
            if f"/{REPOSITORY}" not in uri:
                continue
            digest = digest_of(uri)
            if digest:
                in_use.setdefault(digest, []).append(fn["FunctionName"])
            else:
                unpinned.append(fn["FunctionName"])
    return in_use, unpinned


def preview(ecr, policy_text: str) -> list[dict]:
    """Images the rule would expire, as ECR itself evaluates it."""
    # an earlier preview may still be running; then wait for it below
    with contextlib.suppress(ecr.exceptions.LifecyclePolicyPreviewInProgressException):
        ecr.start_lifecycle_policy_preview(repositoryName=REPOSITORY, lifecyclePolicyText=policy_text)
    results, token = [], None
    for _ in range(60):
        kwargs = {"repositoryName": REPOSITORY, "maxResults": 100}
        if token:
            kwargs["nextToken"] = token
        page = ecr.get_lifecycle_policy_preview(**kwargs)
        if page["status"] == "IN_PROGRESS":
            time.sleep(5)
            continue
        if page["status"] != "COMPLETE":
            raise RuntimeError(f"lifecycle preview ended with status {page['status']}")
        results += [r for r in page.get("previewResults", []) if r.get("action", {}).get("type") == "EXPIRE"]
        token = page.get("nextToken")
        if not token:
            return results
    raise RuntimeError("lifecycle preview did not finish within 5 minutes")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true", help="preview and check only, change nothing")
    args = parser.parse_args()

    ecr = boto3.client("ecr", region_name=REGION)
    lmb = boto3.client("lambda", region_name=REGION)
    policy_text = json.dumps(lifecycle_policy())

    in_use, unpinned = images_in_use(lmb)
    print(f"  [info] {sum(len(v) for v in in_use.values())} functions on {len(in_use)} image(s)")
    if unpinned:
        print(f"  [error] not pinned by digest, cannot be checked: {', '.join(unpinned)}")
        return 1

    expiring = preview(ecr, policy_text)
    sizes = {
        img["imageDigest"]: img.get("imageSizeInBytes", 0)
        for page in ecr.get_paginator("describe_images").paginate(repositoryName=REPOSITORY)
        for img in page["imageDetails"]
    }  # the preview does not report sizes
    size = sum(sizes.get(img["imageDigest"], 0) for img in expiring) / 1e9
    print(f"  [info] the rule would delete {len(expiring)} image(s), about {size:.1f} GB:")
    for img in sorted(expiring, key=lambda i: str(i.get("imagePushedAt"))):
        tags = ",".join(img.get("imageTags", [])) or "untagged"
        print(f"         {str(img.get('imagePushedAt'))[:10]}  {tags}  (rule {img.get('appliedRulePriority')})")

    hits = blocked(expiring, in_use)
    if hits:
        print("  [error] the rule would delete images Lambda functions still run on - not applied:")
        for hit in hits:
            print(f"         {hit}")
        print("  Redeploy those functions on a newer image first.")
        return 1
    print("  [ok] no image in use is on the list")

    if args.dry_run:
        print("  [dry-run] rule not applied")
        return 0
    ecr.put_lifecycle_policy(repositoryName=REPOSITORY, lifecyclePolicyText=policy_text)
    print(f"  [ok] lifecycle rule set on {REPOSITORY}; ECR applies it within 24 hours")
    return 0


if __name__ == "__main__":
    sys.exit(main())
