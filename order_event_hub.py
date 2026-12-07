import asyncio
import queue
import threading
import time
from collections import defaultdict
from typing import Any, Dict, Optional, Tuple

from loguru import logger


def _enqueue_async_drop_oldest(q: asyncio.Queue, event: Dict[str, Any]):
    try:
        q.put_nowait(event)
    except asyncio.QueueFull:
        try:
            q.get_nowait()
        except asyncio.QueueEmpty:
            pass
        try:
            q.put_nowait(event)
        except asyncio.QueueFull:
            pass


class OrderEventHub:
    """进程内订单事件中心，按 user_id 广播订单更新（同时支持同步与异步 SSE 订阅）。"""

    MAX_SUBSCRIBERS_PER_USER = 20

    def __init__(self):
        self._lock = threading.RLock()
        self._subscribers = defaultdict(set)
        self._async_subscribers: Dict[int, set] = defaultdict(set)
        self._cookie_user_cache: Dict[str, Tuple[float, int]] = {}

    def subscribe(self, user_id: int, maxsize: int = 100):
        subscriber = queue.Queue(maxsize=maxsize)
        with self._lock:
            self._subscribers[user_id].add(subscriber)
        return subscriber

    def unsubscribe(self, user_id: int, subscriber):
        with self._lock:
            subscribers = self._subscribers.get(user_id)
            if not subscribers:
                return
            subscribers.discard(subscriber)
            if not subscribers:
                self._subscribers.pop(user_id, None)

    def subscribe_async(self, user_id: int, maxsize: int = 100) -> Tuple[asyncio.AbstractEventLoop, asyncio.Queue]:
        loop = asyncio.get_running_loop()
        q: asyncio.Queue = asyncio.Queue(maxsize=maxsize)
        entry = (loop, q)
        with self._lock:
            subs = self._async_subscribers[user_id]
            while len(subs) >= self.MAX_SUBSCRIBERS_PER_USER:
                subs.pop()
            subs.add(entry)
        return entry

    def unsubscribe_async(self, user_id: int, entry: Tuple[asyncio.AbstractEventLoop, asyncio.Queue]):
        with self._lock:
            subs = self._async_subscribers.get(user_id)
            if not subs:
                return
            subs.discard(entry)
            if not subs:
                self._async_subscribers.pop(user_id, None)

    def publish(self, user_id: int, event: Dict[str, Any]):
        with self._lock:
            subscribers = list(self._subscribers.get(user_id, set()))
            async_subscribers = list(self._async_subscribers.get(user_id, set()))

        for subscriber in subscribers:
            try:
                subscriber.put_nowait(event)
            except queue.Full:
                try:
                    subscriber.get_nowait()
                except queue.Empty:
                    pass

                try:
                    subscriber.put_nowait(event)
                except queue.Full:
                    logger.warning(f"订单事件队列仍然已满，丢弃事件: user_id={user_id}")

        for loop, q in async_subscribers:
            try:
                if not loop.is_closed():
                    loop.call_soon_threadsafe(_enqueue_async_drop_oldest, q, event)
            except RuntimeError:
                pass

    def resolve_user_id(self, cookie_id: str) -> Optional[int]:
        now = time.monotonic()
        cached = self._cookie_user_cache.get(cookie_id)
        if cached and (now - cached[0]) < 60.0:
            return cached[1]
        from db_manager import db_manager
        cookie_info = db_manager.get_cookie_details(cookie_id)
        user_id = cookie_info.get('user_id') if cookie_info else None
        if user_id is not None:
            self._cookie_user_cache[cookie_id] = (now, user_id)
        return user_id


order_event_hub = OrderEventHub()


def build_order_update_event(order: Dict[str, Any], source: str = "unknown") -> Dict[str, Any]:
    return {
        "type": "order.updated",
        "source": source,
        "timestamp": int(time.time() * 1000),
        "order": order,
    }


def publish_order_update_event(order_id: str, source: str = "unknown") -> Optional[Dict[str, Any]]:
    from db_manager import db_manager

    order = db_manager.get_order_by_id(order_id)
    if not order:
        return None

    cookie_id = order.get('cookie_id')
    if not cookie_id:
        return None

    user_id = order_event_hub.resolve_user_id(cookie_id)
    if user_id is None:
        return None

    event = build_order_update_event(order, source=source)
    order_event_hub.publish(user_id, event)
    return event
