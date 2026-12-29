"""The naive baseline: answer from the closest chunks, whoever is asking.

Run with: python -m evaluation.naive_answer "<question>"

WARNING: there is no permission filter here. The model sees whatever search returns. This
module is in the evaluation folder, because that folder is not installed and not part of any
image, so the API cannot import it.
"""

import argparse
import sys

from psycopg import Connection

from copilot.answers import Answer, Passage, answer
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import Budget, BudgetError, CallLog, dollars
from copilot.config import AssistantSettings, MigrationSettings
from copilot.database import connect_as_admin
from copilot.embeddings import Embedder, MiniLmEmbedder
from copilot.metered_model import MeteredModel, ReplyCache
from copilot.model_client import ModelClient, ModelError
from copilot.search import search

PASSAGES = 5


def naive_answer(
    question: str,
    connection: Connection,
    embedder: Embedder,
    model: MeteredModel,
    settings: AssistantSettings,
    purpose: str,
) -> Answer:
    results = search(connection, embedder, question, PASSAGES)
    passages = [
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
    return answer(question, passages, model, settings, purpose)


def start_run(client: ModelClient, settings: AssistantSettings) -> MeteredModel:
    return MeteredModel(
        client,
        CallLog(settings.call_log_file),
        ReplyCache(settings.reply_cache_folder),
        Budget(per_run=settings.run_budget_usd, total=settings.total_budget_usd),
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


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.naive_answer")
    parser.add_argument("question")
    parser.add_argument("--show-prompt", action="store_true", help="also print what was sent")
    arguments = parser.parse_args()
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    model = start_run(AnthropicClient(settings.anthropic_api_key), settings)
    try:
        with connect_as_admin(MigrationSettings()) as connection:
            result = naive_answer(
                arguments.question, connection, MiniLmEmbedder(), model, settings, "ask"
            )
    except (BudgetError, ModelError) as error:
        print(f"{type(error).__name__}: {error}")
        return 1
    if arguments.show_prompt:
        print(f"--- system\n{result.request.system}")
        for message in result.request.messages:
            print(f"\n--- {message.role}\n{message.text}")
        print("\n---\n")
    print(as_text(result))
    return 0


if __name__ == "__main__":
    sys.exit(main())
