"""进程内事件总线：WebSocket / SSE 订阅者共用的广播出口。"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from typing import Any


class EventBus:
    """按 topic 广播消息；每个订阅者有独立有界队列，慢消费者丢弃最旧消息。"""

    def __init__(self, maxsize: int = 64) -> None:
        self._maxsize = maxsize
        self._topics: dict[str, set[asyncio.Queue[dict[str, Any]]]] = defaultdict(set)

    def subscribe(self, *topics: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=self._maxsize)
        for topic in topics:
            self._topics[topic].add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]], *topics: str) -> None:
        for topic in topics:
            subscribers = self._topics.get(topic)
            if subscribers is None:
                continue
            subscribers.discard(queue)
            if not subscribers:
                self._topics.pop(topic, None)

    def publish(self, topic: str, payload: dict[str, Any]) -> None:
        for queue in tuple(self._topics.get(topic, ())):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            queue.put_nowait({"topic": topic, "data": payload})


bus = EventBus()
