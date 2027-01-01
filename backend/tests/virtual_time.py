"""An event loop whose clock only moves when everything is waiting.

A pause takes no real time, and the clock jumps to the moment when it ends. So a test about times
gets the same times on every computer, no matter how busy it is.
"""

import asyncio
import selectors
from collections.abc import Callable, Coroutine
from typing import Any


class _Selector(selectors.DefaultSelector):
    """Instead of waiting, it moves the clock forward."""

    now = 0.0

    def select(self, timeout: float | None = None) -> list[tuple[selectors.SelectorKey, int]]:
        ready = super().select(0)
        if not ready:
            if timeout is None:
                raise RuntimeError("everything waits for something that will never happen")
            self.now += max(timeout, 0)
        return ready


class VirtualLoop(asyncio.SelectorEventLoop):
    def __init__(self) -> None:
        self._virtual = _Selector()
        super().__init__(self._virtual)

    def time(self) -> float:
        return self._virtual.now


def now() -> float:
    """The clock of the running loop."""
    return asyncio.get_running_loop().time()


async def at_once[T](work: Callable[[], T]) -> T:
    """Stands in for asyncio.to_thread. The clock of this loop would run on during a real thread."""
    return work()


def run[T](main: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(main, loop_factory=VirtualLoop)
