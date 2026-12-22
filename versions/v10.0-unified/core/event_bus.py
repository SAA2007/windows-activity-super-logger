import asyncio
import logging
from typing import Any, Callable, Dict, List

logger = logging.getLogger(__name__)


class EventBus:
    """Asynchronous event bus for decoupled inter-service communication."""

    def __init__(self):
        self._subscribers: Dict[str, List[Callable]] = {}

    def subscribe(self, event_type: str, callback: Callable) -> None:
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        if callback not in self._subscribers[event_type]:
            self._subscribers[event_type].append(callback)
            logger.debug(f"Subscribed {getattr(callback, '__qualname__', callback)} to '{event_type}'")

    def unsubscribe(self, event_type: str, callback: Callable) -> None:
        if event_type in self._subscribers and callback in self._subscribers[event_type]:
            self._subscribers[event_type].remove(callback)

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
                        asyncio.create_task(self._run_safe(event_type, callback, data))
                else:
                    callback(data)
            except Exception as e:
                logger.error(f"Error invoking subscriber for '{event_type}': {e}", exc_info=True)

        if wait and tasks:
            await asyncio.gather(*tasks, return_exceptions=True)

    async def _run_safe(self, event_type: str, coro_func: Callable, data: Any) -> None:
        try:
            await coro_func(data)
        except Exception as e:
            logger.error(f"Error in async subscriber for '{event_type}': {e}", exc_info=True)
