"""
Query service: question → English search query → embed → retrieve chunks → build prompt → LLM → answer.

The indexed documents are English. A question in another language (for example "Was ist NIST?")
scores below the similarity threshold, so the question is first rewritten into an English search
query. The answer is given in the language of the question.
"""

import json

from aiplatform.chat_metrics import ChatMetrics
from aiplatform.llm import LLMProvider, Message, get_llm_provider
from aiplatform.retrieval.embedder import Embedder
from aiplatform.retrieval.public_source import public_source
from aiplatform.retrieval.vector_store import SearchResult, VectorStore
from apps.rag_demo.api.schemas import QueryRequest, QueryResponse, SourceReference
from sqlalchemy.ext.asyncio import AsyncSession

_RAG_SYSTEM_PROMPT = """\
You are a knowledgeable assistant that answers questions using only the provided context.
Cite your sources by referencing the [1], [2], etc. labels in your response.
If the context does not contain sufficient information to answer the question confidently, \
say so clearly — do not speculate or invent information.\
"""

# Appended to every system prompt, also to custom ones passed in by other apps.
_LANGUAGE_RULE = "\nAlways answer in the language of the question, even though the context is in English."

_SEARCH_QUERY_PROMPT = """\
You turn a user's question into a search query for English documents.
Return JSON only, no other text: {"query": "<the question in English, same meaning, no added facts>", \
"language": "<ISO 639-1 code of the question's language>"}\
"""

_NOT_FOUND = {
    "de": "Dazu habe ich in den Dokumenten keine passenden Informationen gefunden. "
          "Bitte formulieren Sie die Frage anders.",
    "fr": "Je n'ai pas trouvé d'informations pertinentes dans les documents. "
          "Veuillez reformuler votre question.",
    "it": "Non ho trovato informazioni pertinenti nei documenti. "
          "Provi a riformulare la domanda.",
    "en": "I could not find relevant information to answer your question. "
          "Please try rephrasing, or make sure the relevant documents have been ingested.",
}


async def _search_query(provider, question: str) -> tuple[str, str, int, int]:
    """Return the English search query, the question's language code and the tokens used.

    Falls back to the original question if the model call or its JSON fails, so retrieval
    never breaks because of this step.
    """
    try:
        response = await provider.complete(
            [Message(role="user", content=question)],
            system_prompt=_SEARCH_QUERY_PROMPT,
            max_tokens=120,
        )
        text = response.content.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        data = json.loads(text.strip())
        query = str(data.get("query") or "").strip() or question
        language = str(data.get("language") or "en").strip().lower()[:2]
        return query, language, response.input_tokens, response.output_tokens
    except Exception:  # noqa: BLE001 - any failure falls back to the original question
        return question, "en", 0, 0


class QueryService:
    def __init__(
        self,
        session: AsyncSession,
        app_name: str | list[str] | None = "rag_demo",
        system_prompt: str = _RAG_SYSTEM_PROMPT,
        similarity_threshold: float | None = None,
        metrics: ChatMetrics | None = None,
    ) -> None:
        self._session = session
        self._app_name = app_name
        self._system_prompt = system_prompt
        self._similarity_threshold = similarity_threshold
        self._metrics = metrics or ChatMetrics()  # callers without monitoring just drop it

    async def query(self, request: QueryRequest) -> QueryResponse:
        provider = get_llm_provider()
        self._metrics.model = provider.default_chat_model

        # 1. Rewrite the question into an English search query
        search_query, language, rewrite_in, rewrite_out = await _search_query(provider, request.question)
        self._metrics.record_tokens(rewrite_in, rewrite_out)

        # 2. Retrieve relevant chunks
        results = await self._search(provider, search_query, request.top_k)

        return await self._answer(provider, request.question, language, results, rewrite_in, rewrite_out)

    async def _search(self, provider: LLMProvider, search_query: str, top_k: int) -> list[SearchResult]:
        query_embedding = await Embedder(provider).embed_query(search_query)
        return await VectorStore(self._session).search(
            query_embedding.vector,
            top_k=top_k,
            app_name=self._app_name,
            similarity_threshold=self._similarity_threshold,
        )

    async def _answer(
        self,
        provider: LLMProvider,
        question: str,
        language: str,
        results: list[SearchResult],
        rewrite_in: int,
        rewrite_out: int,
    ) -> QueryResponse:
        self._metrics.record_hits(results)

        # 3. Short-circuit if nothing was found — don't waste a second LLM call
        if not results:
            return QueryResponse(
                answer=_NOT_FOUND.get(language, _NOT_FOUND["en"]),
                sources=[],
                model=provider.default_chat_model,
                input_tokens=rewrite_in,
                output_tokens=rewrite_out,
            )

        # 4. Build numbered context blocks
        context_blocks = [
            f"[{i}] {r.content}\nSource: {public_source(r.source_uri)}"
            for i, r in enumerate(results, start=1)
        ]
        context = "\n\n".join(context_blocks)

        # 5. Call LLM with the original question, so it answers in that language
        messages = [
            Message(
                role="user",
                content=f"Context:\n{context}\n\nQuestion: {question}",
            ),
        ]
        llm_response = await provider.complete(messages, system_prompt=self._system_prompt + _LANGUAGE_RULE)
        self._metrics.record_tokens(llm_response.input_tokens, llm_response.output_tokens)
        self._metrics.record_answer(llm_response.content, llm_response.model)

        # 6. Build source references (truncate excerpt to keep response lean)
        sources = [
            SourceReference(
                chunk_id=str(r.chunk_id),
                source_uri=public_source(r.source_uri),
                score=None if r.score is None else round(r.score, 4),
                excerpt=r.content[:300].strip(),
            )
            for r in results
        ]

        return QueryResponse(
            answer=llm_response.content,
            sources=sources,
            model=llm_response.model,
            input_tokens=llm_response.input_tokens + rewrite_in,
            output_tokens=llm_response.output_tokens + rewrite_out,
        )
