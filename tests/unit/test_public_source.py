"""The public chat must not show local paths: they contain user and folder names."""

import pytest
from aiplatform.retrieval.public_source import public_source


@pytest.mark.parametrize(("stored", "shown"), [
    (r"C:\Users\someone\project\data\raw\nist.pdf", "nist.pdf"),
    ("D:/data/nist.pdf", "nist.pdf"),
    ("/home/someone/nist.pdf", "nist.pdf"),
    ("file:///home/someone/nist.pdf", "nist.pdf"),
    (r"skill://C:\Users\someone\skills\a\SKILL.md", "SKILL.md"),
    ("\\\\server\\share\\nist.pdf", "nist.pdf"),
    ("https://aws.amazon.com/bedrock/pricing/", "https://aws.amazon.com/bedrock/pricing/"),
    ("table://radar_entries", "table://radar_entries"),
    ("skill://competitor/reports/2026/12/a.json", "skill://competitor/reports/2026/12/a.json"),
    ("manual", "manual"),
])
def test_public_source(stored, shown):
    assert public_source(stored) == shown
