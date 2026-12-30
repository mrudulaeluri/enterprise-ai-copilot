"""The only way the project calls a model: with a cache, budgets, a record and retries."""

import hashlib
import json
import os
import time
import uuid
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from copilot.call_log import Budget, CallLog
from copilot.model_client import ModelClient, ModelError, ModelReply, ModelRequest, StopReason
from copilot.pricing import cost, highest_cost

# Called with the request, its purpose and whether the cache answers it.
type Observer = Callable[[ModelRequest, str, bool], None]

ATTEMPTS = 3
_LONGEST_WAIT = 30.0


class MeteredReply(BaseModel):
    model_config = ConfigDict(frozen=True)

    reply: ModelReply
    cost_usd: Decimal
    seconds: float
    from_cache: bool


class ReplyCache:
    """One file for each request, named after a hash of everything in the request."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        folder.mkdir(parents=True, exist_ok=True)

    def _file(self, provider: str, request: ModelRequest) -> Path:
        fields = request.model_dump(mode="json")
        if request.effort is None:
            del fields["effort"]  # Added later. Older requests keep their key without it.
        content = json.dumps([provider, fields], sort_keys=True)
        return self._folder / f"{hashlib.sha256(content.encode()).hexdigest()}.json"

    def get(self, provider: str, request: ModelRequest) -> ModelReply | None:
        file = self._file(provider, request)
        if not file.exists():
            return None
        return ModelReply.model_validate(json.loads(file.read_text(encoding="utf-8"))["reply"])

    def put(self, provider: str, request: ModelRequest, reply: ModelReply) -> None:
        content = {
            "provider": provider,
            "request": request.model_dump(mode="json"),
            "reply": reply.model_dump(mode="json"),
        }
        file = self._file(provider, request)
        # Renaming is atomic, so nobody reads half a file.
        unfinished = file.with_suffix(f".{uuid.uuid4().hex}.tmp")
        unfinished.write_text(json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(unfinished, file)


class MeteredModel:
    """One run. Everything it spends counts toward the same run budget."""

    def __init__(
        self,
        client: ModelClient,
        log: CallLog,
        cache: ReplyCache,
        budget: Budget,
        sleep: Callable[[float], None] = time.sleep,
        observer: Observer | None = None,
    ) -> None:
        self.run_id = uuid.uuid4().hex
        self._client = client
        self._log = log
        self._cache = cache
        self._budget = budget
        self._sleep = sleep
        self._observer = observer

    def spent(self) -> Decimal:
        """What this run has cost so far."""
        return self._log.spent(self.run_id)

    def send(self, request: ModelRequest, purpose: str) -> MeteredReply:
        started = time.perf_counter()
        highest = highest_cost(request)  # Also refuses a model without a price.
        cached = self._cache.get(self._client.provider, request)
        if cached is not None:
            self._observe(request, purpose, from_cache=True)
            seconds = time.perf_counter() - started
            self._log.record_cached(self.run_id, purpose, request, cached, seconds)
            return MeteredReply(reply=cached, cost_usd=Decimal(0), seconds=seconds, from_cache=True)

        spent = Decimal(0)
        for attempt in range(1, ATTEMPTS + 1):
            try:
                reply, price = self._attempt(request, purpose, highest)
            except ModelError as error:
                wait = 2.0 ** (attempt - 1) if error.wait_seconds is None else error.wait_seconds
                if not error.retry or attempt == ATTEMPTS or wait > _LONGEST_WAIT:
                    raise
                spent += highest if error.may_be_billed else 0
                self._sleep(wait)
            else:
                break
        # The same request can succeed the next time after a schema failure.
        if reply.stop_reason is not StopReason.SCHEMA_FAILED:
            self._cache.put(self._client.provider, request, reply)
        seconds = time.perf_counter() - started
        return MeteredReply(reply=reply, cost_usd=spent + price, seconds=seconds, from_cache=False)

    def _observe(self, request: ModelRequest, purpose: str, *, from_cache: bool) -> None:
        if self._observer is not None:
            self._observer(request, purpose, from_cache)

    def _attempt(
        self, request: ModelRequest, purpose: str, highest: Decimal
    ) -> tuple[ModelReply, Decimal]:
        """One call. If its cost stays unknown, the highest possible cost is recorded."""
        call_id = self._log.reserve(self.run_id, purpose, request, highest, self._budget)
        # The last step before the request leaves. If it fails, nothing is sent.
        self._observe(request, purpose, from_cache=False)
        started = time.perf_counter()
        outcome, price, usage = "interrupted", highest, None
        try:
            reply = self._client.send(request)
            outcome, usage = reply.stop_reason.value, reply.usage
            price = cost(request.model, usage)
            return reply, price
        except ModelError as error:
            outcome = error.outcome
            price = highest if error.may_be_billed else Decimal(0)
            raise
        finally:
            self._log.finish(call_id, outcome, price, usage, time.perf_counter() - started)
