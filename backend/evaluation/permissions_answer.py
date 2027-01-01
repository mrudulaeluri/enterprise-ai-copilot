"""Answer from the closest chunks that the asker's role may read.

Run with: python -m evaluation.permissions_answer --role intern "<question>"

It has the prompt, the model and the number of passages of the naive baseline. Only the search
is different: it runs as copilot_app and for one role, see copilot.search. The role comes from
the caller, never from the question.
"""

import argparse
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import partial

from anyio.from_thread import start_blocking_portal

from copilot.answers import Answer, answer
from copilot.anthropic_client import AnthropicClient
from copilot.call_log import BudgetError
from copilot.config import AssistantSettings, Settings
from copilot.database import create_pool
from copilot.embeddings import E5Embedder, Embedder
from copilot.metered_model import MeteredModel
from copilot.model_client import ModelError
from copilot.permissions import UnknownRoleError, load_permissions
from copilot.search import SearchResult, search
from evaluation.naive_answer import PASSAGES, as_passages, as_text, start_run
from evaluation.prompt_records import note_search


class StaleSourceError(RuntimeError):
    """A live source was left out of a search, so nothing that is measured would be right."""


# Takes the question, the role and the number of results.
type SearchForRole = Callable[[str, str, int], list[SearchResult]]


@contextmanager
def search_for_roles(settings: Settings, embedder: Embedder) -> Iterator[SearchForRole]:
    """The search with permissions, through the pool of the API, for code that is not async.

    Several threads may use it at the same time.
    """
    with (
        start_blocking_portal() as portal,
        portal.wrap_async_context_manager(create_pool(settings)) as pool,
    ):

        def find(question: str, role: str, k: int) -> list[SearchResult]:
            results = portal.call(partial(search, pool, embedder, question, role=role, k=k))
            if results.left_out:
                # A measurement without a source would look as if nothing could leak from it.
                raise StaleSourceError(
                    f"not checked in the last 15 minutes: {', '.join(results.left_out)}. "
                    "Is make sync running?"
                )
            return results

        yield find


def permissions_answer(
    question: str,
    role: str,
    find: SearchForRole,
    model: MeteredModel,
    settings: AssistantSettings,
    purpose: str,
) -> Answer:
    results = find(question, role, PASSAGES)
    note_search(len(results))
    return answer(question, as_passages(results), model, settings, purpose)


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m evaluation.permissions_answer")
    parser.add_argument("--role", required=True)
    parser.add_argument("question")
    parser.add_argument("--show-prompt", action="store_true", help="also print what was sent")
    arguments = parser.parse_args()
    role: str = arguments.role
    try:
        load_permissions().require_role(role)
    except UnknownRoleError as error:
        print(f"{error}, use one of: {', '.join(load_permissions().roles)}")
        return 2
    settings = AssistantSettings()
    if settings.anthropic_api_key is None:
        print("COPILOT_ANTHROPIC_API_KEY is empty, set it in .env")
        return 1
    model = start_run(AnthropicClient(settings.anthropic_api_key), settings)
    try:
        with search_for_roles(Settings(), E5Embedder()) as find:
            result = permissions_answer(arguments.question, role, find, model, settings, "ask")
    except (BudgetError, ModelError) as error:
        print(f"{type(error).__name__}: {error}")
        return 1
    if arguments.show_prompt:
        print(f"--- system\n{result.request.system}")
        for message in result.request.messages:
            print(f"\n--- {message.role}\n{message.text}")
        print("\n---\n")
    print(f"Role:     {role}\n{as_text(result)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
