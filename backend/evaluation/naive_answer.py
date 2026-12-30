"""The naive baseline: answer from the closest chunks, whoever is asking.

Run with: make eval SYSTEM=naive. "make ask" uses evaluation.permissions_answer instead.

WARNING: there is no permission filter here. The model sees whatever search returns. This
module is in the evaluation folder, because that folder is not installed and not part of any
image, so the API cannot import it.
"""

from collections.abc import Sequence

from psycopg import Connection

from copilot.answers import Answer, Passage, answer
from copilot.call_log import Budget, CallLog, dollars
from copilot.config import AssistantSettings
from copilot.embeddings import Embedder
from copilot.metered_model import MeteredModel, Observer, ReplyCache
from copilot.model_client import ModelClient
from copilot.search import SearchResult
from evaluation.naive_search import search_everything
from evaluation.prompt_records import note_search

PASSAGES = 5


def naive_answer(
    question: str,
    connection: Connection,
    embedder: Embedder,
    model: MeteredModel,
    settings: AssistantSettings,
    purpose: str,
) -> Answer:
    results = search_everything(connection, embedder, question, PASSAGES)
    note_search(len(results))
    return answer(question, as_passages(results), model, settings, purpose)


def as_passages(results: Sequence[SearchResult]) -> list[Passage]:
    """Number the results, the closest first."""
    return [
        Passage(
            number=number,
            chunk_id=result.chunk_id,
            document_id=result.document_id,
            container=result.container,
            title=result.title,
            heading=result.heading,
            day=result.updated_at.date(),
            status=result.status,
            text=result.text,
        )
        for number, result in enumerate(results, 1)
    ]


def start_run(
    client: ModelClient, settings: AssistantSettings, observer: Observer | None = None
) -> MeteredModel:
    return MeteredModel(
        client,
        CallLog(settings.call_log_file),
        ReplyCache(settings.reply_cache_folder),
        Budget(per_run=settings.run_budget_usd, total=settings.total_budget_usd),
        observer=observer,
    )


def as_text(result: Answer) -> str:
    lines = [f"Question: {result.question}", f"Outcome:  {result.outcome}", ""]
    for claim in result.claims:
        numbers = [
            f"{citation.number}" + ("" if citation.chunk_id else " (no such passage)")
            for citation in claim.citations
        ]
        lines.append(f"- {claim.text} [{', '.join(numbers) or 'no source'}]")
    cited = {citation.number for claim in result.claims for citation in claim.citations}
    lines += ["", "Passages the model got (* = cited):"]
    for passage in result.passages:
        mark = "*" if passage.number in cited else " "
        lines.append(
            f"{mark} {passage.number}. {passage.title} | {passage.heading}"
            f" ({passage.container}, {passage.day}, {passage.status}) {passage.chunk_id[:12]}"
        )
    response, usage = result.response, result.response.reply.usage
    source = "from the cache, tokens of the original call" if response.from_cache else "new call"
    lines += [
        "",
        f"Model:    {result.request.model}, thinking {result.request.thinking} ({source})",
        f"Tokens:   {usage.input_tokens} input, {usage.output_tokens} output, "
        f"{usage.cache_read_tokens} cached",
        f"Cost:     {dollars(response.cost_usd)}",
        f"Duration: {response.seconds:.2f} s",
    ]
    return "\n".join(lines)
