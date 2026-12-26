"""Governance register for the monitoring page: facts that no table can deliver.

Kept in code on purpose: every change is reviewed and dated in Git. Update it when a model is
switched, a provider announces a shutdown, the test questions are run again or a point is closed.
Served by a public endpoint, so no secrets and no details that would help an attacker.
"""

from dataclasses import dataclass
from datetime import date

from aiplatform.settings import settings


@dataclass(frozen=True)
class ModelFacts:
    input_usd_per_million: float | None = None  # list price, standard tier
    output_usd_per_million: float | None = None
    shutdown: date | None = None  # None: the provider has not announced one


# Sources: developers.openai.com/api/docs/deprecations and developers.openai.com/docs/pricing
MODEL_FACTS_CHECKED_ON = date(2026, 12, 25)
MODEL_FACTS = {
    "gpt-6-luna": ModelFacts(0.10, 0.50),
    "gpt-6.1-terra": ModelFacts(1.00, 5.00),
    "gpt-4o-mini": ModelFacts(shutdown=date(2027, 1, 14)),
    "text-embedding-3-small": ModelFacts(),
}


@dataclass(frozen=True)
class ModelInUse:
    component: str
    model: str


def models_in_use() -> list[ModelInUse]:
    """What runs in production. This Lambda knows only its own settings; the other functions are
    deployed separately, so their model is written down here."""
    chat = settings.openai_chat_model if settings.llm_provider == "openai" else settings.anthropic_chat_model
    return [
        ModelInUse("AI Chat", settings.platform_chat_model if settings.llm_provider == "openai" else chat),
        ModelInUse("Demo chat on the website", chat),
        ModelInUse("Search (embeddings)", settings.openai_embedding_model),
        ModelInUse("Consulting Accelerator", "gpt-6-luna"),
        ModelInUse("Radars, content and synthesis", "gpt-4o-mini"),
        ModelInUse("Corporate API (offline)", "gpt-4o-mini"),
    ]


@dataclass(frozen=True)
class QualityCheck:
    checked_on: date
    usable_answers: int
    questions: int
    scope: str


# Fixed questions, answers judged by reading them. Not an automated evaluation.
QUALITY_CHECK = QualityCheck(date(2026, 12, 24), 10, 10, "AI Chat")
QUALITY_CHECK_VALID_DAYS = 90


@dataclass(frozen=True)
class OpenPoint:
    title: str
    due: date | None = None
    note: str = ""


OPEN_POINTS = [
    OpenPoint("Move the radars, content and synthesis functions to gpt-6-luna", date(2027, 1, 11)),
    OpenPoint("Move the corporate API to gpt-6-luna", note="Before its next demo"),
    OpenPoint("One dependency alert is waiting for a fix", note="The affected function is not used"),
]
