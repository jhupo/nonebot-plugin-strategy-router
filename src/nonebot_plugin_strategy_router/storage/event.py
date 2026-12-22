"""Opt-in native event snapshots. Data never chooses an import or loads a plugin."""

import json
import sys
from copy import deepcopy
from inspect import isclass

from nonebot import get_bots
from nonebot.adapters import Bot, Event
from nonebot.compat import type_validate_python


def plain_event(event):
    """Only replay native text with no hidden quote, media or opaque event extras."""
    if getattr(event, "model_extra", None):
        return False
    if any(
        getattr(event, key, None) is not None
        for key in (
            "reply",
            "reply_to_message",
            "quote",
            "media_group_id",
            "forward_origin",
            "attachment",
            "attachments",
        )
    ):
        return False
    # An additional structured field can hide a quoted message or a file even on a text event.
    for key, value in event.model_dump().items():
        if key in ("message", "original_message"):
            continue
        if key == "sender" and isinstance(value, dict):
            if any(isinstance(v, (dict, list, tuple, bytes)) for v in value.values()):
                return False
        elif isinstance(value, (dict, list, tuple, bytes)):
            return False
    message = event.get_message()
    original = getattr(event, "original_message", message)
    return (
        bool(message)
        and original == message
        and all(
            segment.is_text() and set(segment.data) == {"text"} and isinstance(segment.data["text"], str)
            for segment in message
        )
        and getattr(event, "raw_message", str(message)) == str(message)
    )


def encode(bot, event, request, enabled):
    if not enabled or request.notice or not isinstance(bot, Bot):
        return None
    try:
        data = {
            "adapter": bot.adapter.get_name(),
            "bot": str(bot.self_id),
            "module": type(event).__module__,
            "model": type(event).__name__,
            "event": event.model_dump(mode="json", by_alias=True),
            "text": request.text,
            "target": request.target,
            "ambient": request.ambient,
        }
        raw = json.dumps(data, ensure_ascii=False, allow_nan=False).encode()
        if len(raw) > 131072:
            return None
        data = json.loads(raw)
        restored = decode(bot, data)
        if type(restored) is not type(event) or restored.get_message() != event.get_message():
            return None
        return data
    except Exception:
        # A platform-specific serializer must never break normal message delivery.
        return None


def decode(bot: Bot, data: dict) -> Event:
    if not isinstance(data, dict) or data.get("bot") != str(bot.self_id):
        raise ValueError("Stored bot mismatch")
    raw = data.get("event")
    if not isinstance(raw, dict):
        raise ValueError("Invalid event snapshot")
    if data.get("adapter") != bot.adapter.get_name():
        raise ValueError("Stored adapter mismatch")
    # Only use classes already loaded by the active bot's adapter package.
    package = type(bot).__module__.rpartition(".")[0]
    module = data.get("module")
    if not isinstance(module, str) or not isinstance(data.get("model"), str) or module not in sys.modules:
        raise ValueError("Invalid event model")
    if not package or not (module == package or module.startswith(package + ".")):
        raise ValueError("Unrelated event module")
    model = vars(sys.modules[module]).get(data["model"])
    if not isclass(model) or not issubclass(model, Event) or model.__module__ != module:
        raise ValueError("Unknown event model")
    event = type_validate_python(model, deepcopy(raw))
    if event.model_dump(mode="json", by_alias=True) != raw:
        raise ValueError("Lossy event round trip")
    if event.get_type() != "message" or str(getattr(event, "self_id", bot.self_id)) != str(bot.self_id):
        raise ValueError("Stored message does not belong to this bot")
    return event


def restore(data):
    try:
        bot = get_bots().get(data["bot"])
        return (bot, decode(bot, data)) if bot else None
    except Exception:
        return None
