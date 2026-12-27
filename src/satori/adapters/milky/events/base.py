from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import datetime

from satori import EventType
from satori.model import Event, Login, LoginStatus, MessageObject

from ..utils import MilkyNetwork

EventHandler = Callable[[Login, MilkyNetwork, dict], Awaitable[Event | None]]

event_handlers: dict[str, EventHandler] = {}


def register_event(event_type: str):
    def decorator(func: EventHandler):
        event_handlers[event_type] = func
        return func

    return decorator


@register_event("bot_offline")
async def bot_offline(login, net, raw):
    login.status = LoginStatus.DISCONNECT
    return Event(
        EventType.LOGIN_UPDATED,
        datetime.fromtimestamp(raw.get("time", datetime.now().timestamp())),
        login=login,
        message=MessageObject("", (raw.get("data") or {}).get("reason", "")),
    )
