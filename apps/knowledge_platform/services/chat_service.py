"""
AI Chat of the knowledge platform: one planning call, one retrieval, one answer.

Similarity search alone cannot answer "what is new", "which technologies are on Adopt" or "what does
model X cost": weekly reports look alike whatever their date, and prices are not indexed at all.
Those answers are in the pipeline tables. The planning call therefore also picks the source, and the
rows are read with fixed queries (platform_facts.py). Everything else, and every question the tables
have no rows for, still goes to the vector search.

Still single-pass (ADR 0002): no loops, and the same two LLM calls per question as before.
"""

import json
import logging
from datetime import UTC, date, datetime

from aiplatform.llm import LLMProvider, LLMProviderName, LLMResponse, Message, get_llm_provider
from aiplatform.settings import settings
from apps.knowledge_platform.services.platform_facts import SOURCES, Plan, load_facts
from apps.rag_demo.api.schemas import QueryRequest, QueryResponse
from apps.rag_demo.services.query_service import QueryService

logger = logging.getLogger(__name__)

_PLAN_PROMPT = """\
You route a user's question to a data source. Today is {today}.
Return JSON only, no other text:
{{"query": "<the question in English, same meaning, no added facts>",
"language": "<ISO 639-1 code of the question's language>",
"source": "news|radar|prices|regulatory|documents",
"subjects": ["<name to filter by>"],
"since": "<YYYY-MM-DD or null>",
"category": "<Adopt|Trial|Assess|Hold or null>"}}

Sources:
- news: news, announcements, changes or signals about AI vendors and their products
- radar: the Technology Radar, its report, or how technologies are rated (Adopt, Trial, Assess, Hold)
- prices: token prices of language models
- regulatory: changes in laws, standards and compliance frameworks, or the latest regulatory report
- documents: everything else, such as definitions, content of a framework, how this platform works

subjects: short distinctive names as written in English news, such as "Bedrock" instead of "Amazon
Bedrock service", or "Claude Opus". Empty if the question names no vendor, product, model or framework.
since: only if the question names a period. "since October" means the first day of the most recent October.
"""

_ANSWER_PROMPT = """\
You answer questions using only the provided context. Today is {today}.
Cite your sources with their labels [1], [2], etc.
Give the date of every news item, change, report or price you mention, and put the newest first.
Merge entries that report the same event. If the context lists names or numbers the user asked for, \
give them completely.
The context may be a selection, so do not claim that it is everything that happened.
If the context does not answer the question, say so clearly. Do not speculate or invent information.\
"""


def parse_plan(text: str, question: str) -> Plan:
    """Plan from the model's JSON. Anything unusable falls back to a document search."""
    fallback = Plan(query=question)
    try:
        data = json.loads(text.strip().removeprefix("```json").removeprefix("```").removesuffix("```"))
    except json.JSONDecodeError:
        return fallback
    if not isinstance(data, dict):
        return fallback
    subjects = data.get("subjects")
    try:
        since = date.fromisoformat(str(data.get("since")))
    except ValueError:
        since = None
    category = str(data.get("category") or "").capitalize()
    return Plan(
        query=str(data.get("query") or "").strip() or question,
        language=str(data.get("language") or "en").strip().lower()[:2],
        source=data.get("source") if data.get("source") in SOURCES else "documents",
        subjects=[str(s).strip() for s in subjects if str(s).strip()][:5] if isinstance(subjects, list) else [],
        since=since,
        category=category if category in ("Adopt", "Trial", "Assess", "Hold") else None,
    )


class _FallbackProvider:
    """The chat model, with the platform's default model as a backup for a failed call."""

    def __init__(self, primary: LLMProvider, backup: LLMProvider) -> None:
        self._primary = primary
        self._backup = backup
        self.default_chat_model = primary.default_chat_model
        self.embed = backup.embed
        self.embed_batch = backup.embed_batch

    async def complete(self, messages: list[Message], **kwargs) -> LLMResponse:
        try:
            response = await self._primary.complete(messages, **kwargs)
            if response.content.strip():
                return response
            logger.warning("%s returned an empty answer, using the backup model", self.default_chat_model)
        except Exception:  # noqa: BLE001 - whatever went wrong, the backup model may still answer
            logger.exception("%s failed, using the backup model", self.default_chat_model)
        return await self._backup.complete(messages, **kwargs)


def chat_provider() -> LLMProvider | _FallbackProvider:
    default = get_llm_provider()
    if settings.llm_provider != LLMProviderName.OPENAI:
        return default
    if settings.platform_chat_model == settings.openai_chat_model:
        return default
    return _FallbackProvider(get_llm_provider(chat_model=settings.platform_chat_model), default)


class ChatService(QueryService):
    async def query(self, request: QueryRequest) -> QueryResponse:
        provider = chat_provider()
        self._metrics.model = provider.default_chat_model
        today = datetime.now(UTC).date().isoformat()

        planned = await provider.complete(
            [Message(role="user", content=request.question)],
            system_prompt=_PLAN_PROMPT.format(today=today),
            max_tokens=250,
        )
        self._metrics.record_tokens(planned.input_tokens, planned.output_tokens)
        plan = parse_plan(planned.content, request.question)

        results = await load_facts(self._session, plan)
        if results:
            self._metrics.source = plan.source
        else:
            results = await self._search(provider, plan.query, request.top_k)

        self._system_prompt = _ANSWER_PROMPT.format(today=today)
        return await self._answer(
            provider, request.question, plan.language, results, planned.input_tokens, planned.output_tokens
        )
