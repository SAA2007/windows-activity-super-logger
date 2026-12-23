"""Bounded asynchronous EventBus for decoupled v11 inter-service communication."""

from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)


class EventBus:
    """Async pub/sub bus with concurrency bounding to prevent runaway background tasks."""

    def __init__(self, max_concurrent_tasks: int = 16):
        self._subscribers: Dict[str, List[Callable]] = {}
        self._max_concurrent_tasks = max(1, int(max_concurrent_tasks))
        self._semaphore: asyncio.Semaphore | None = None

    def _get_sem(self) -> asyncio.Semaphore:
        if self._semaphore is None:
            self._semaphore = asyncio.Semaphore(self._max_concurrent_tasks)
        return self._semaphore

    def subscribe(self, event_type: str, callback: Callable) -> None:
        subs = self._subscribers.setdefault(event_type, [])
        if callback not in subs:
            subs.append(callback)

    def unsubscribe(self, event_type: str, callback: Callable) -> None:
        subs = self._subscribers.get(event_type)
        if subs and callback in subs:
            subs.remove(callback)

    async def publish(self, event_type: str, data: Any = None, wait: bool = False) -> None:
        callbacks = list(self._subscribers.get(event_type, []))
        if not callbacks:
            return

        tasks = []
        for callback in callbacks:
            try:
                if asyncio.iscoroutinefunction(callback):
                    if wait:
                        tasks.append(self._run_safe(event_type, callback, data))
                    else:
                        asyncio.create_task(self._run_bounded(event_type, callback, data))
                else:
                    callback(data)
            except Exception as exc:
                logger.error("Subscriber dispatch error for '%s': %s", event_type, exc, exc_info=True)

        if wait and tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_bounded(self, event_type: str, coro_func: Callable, data: Any) -> None:
        async with self._get_sem():
            await self._run_safe(event_type, coro_func, data)

    async def _run_safe(self, event_type: str, coro_func: Callable, data: Any) -> None:
        try:
            await coro_func(data)
        except Exception as exc:
            logger.error("Async subscriber error for '%s': %s", event_type, exc, exc_info=True)
