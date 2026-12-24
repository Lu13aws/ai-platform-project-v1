"""Newer OpenAI models reject max_tokens, and temperature unless reasoning is off."""

import pytest
from aiplatform.llm.openai_provider import _limits


@pytest.mark.parametrize(("model", "expected"), [
    ("gpt-4o-mini", {"max_tokens": 120, "temperature": 0.0}),
    ("gpt-4.1", {"max_tokens": 120, "temperature": 0.0}),
    ("gpt-5.6-luna", {"max_completion_tokens": 120, "temperature": 0.0, "reasoning_effort": "none"}),
    ("gpt-6-luna", {"max_completion_tokens": 120, "temperature": 0.0, "reasoning_effort": "none"}),
    ("gpt-10", {"max_completion_tokens": 120, "temperature": 0.0, "reasoning_effort": "none"}),
    ("o4-mini", {"max_completion_tokens": 120}),
])
def test_limits_match_the_model_family(model, expected):
    assert _limits(model, 120, 0.0) == expected
