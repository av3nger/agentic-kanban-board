"""In-process pub/sub for SSE.

Each work item has a queue per subscriber. The ``WorkflowRunner`` publishes
typed events; SSE endpoints attach a queue and forward them to clients.
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from app.streaming.events import WorkflowStreamEvent


class StreamPubSub:
    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self._subscribers: dict[int, set[asyncio.Queue[tuple[int, WorkflowStreamEvent]]]] = (
            defaultdict(set)
        )

    async def publish(self, work_item_id: int, event: WorkflowStreamEvent, *, event_id: int = 0) -> None:
        async with self._lock:
            queues = list(self._subscribers.get(work_item_id, ()))
        for queue in queues:
            queue.put_nowait((event_id, event))

    @asynccontextmanager
    async def subscribe(self, work_item_id: int) -> AsyncIterator[asyncio.Queue]:
        queue: asyncio.Queue[tuple[int, WorkflowStreamEvent]] = asyncio.Queue()
        async with self._lock:
            self._subscribers[work_item_id].add(queue)
        try:
            yield queue
        finally:
            async with self._lock:
                self._subscribers[work_item_id].discard(queue)
                if not self._subscribers[work_item_id]:
                    del self._subscribers[work_item_id]
