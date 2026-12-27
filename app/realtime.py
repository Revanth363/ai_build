import asyncio
import json
from collections import defaultdict
from typing import Any


class TrackingBroadcaster:
    """In-memory pub/sub for SSE order tracking streams."""

    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[str]]] = defaultdict(set)

    def subscribe(self, order_id: str) -> asyncio.Queue[str]:
        queue: asyncio.Queue[str] = asyncio.Queue(maxsize=100)
        self._subscribers[order_id].add(queue)
        return queue

    def unsubscribe(self, order_id: str, queue: asyncio.Queue[str]) -> None:
        subs = self._subscribers.get(order_id)
        if subs and queue in subs:
            subs.remove(queue)
            if not subs:
                self._subscribers.pop(order_id, None)

    async def publish(self, order_id: str, event_type: str, payload: dict[str, Any]) -> None:
        subs = self._subscribers.get(order_id)
        if not subs:
            return
        data = json.dumps({"event": event_type, "data": payload})
        for queue in list(subs):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            await queue.put(data)


broadcaster = TrackingBroadcaster()
