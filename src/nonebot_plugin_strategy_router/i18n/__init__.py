"""Tarina catalog shared with Alconna and the host's language selector."""

from pathlib import Path

from tarina.lang import lang

from .model import Lang as Lang

# Tarina may select the OS language while loading a catalog. Keep the host's choice.
_previous = lang.current
try:
    lang.load(Path(__file__).parent)
finally:
    if lang.current != _previous:
        lang.select(_previous)

msg = Lang.strategy_router


def t(key: str) -> str:
    """Look up keys determined by a task status or an exception at runtime."""
    return lang.require("strategy_router", key)


def words(key: str) -> frozenset[str]:
    return frozenset(
        word.casefold()
        for locale in lang.locales_in(__package__.removesuffix(".i18n"))
        for word in lang.require("strategy_router", "words." + key, locale).split("|")
    )
