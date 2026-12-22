import json
import re
from pathlib import Path
from string import Formatter

import pytest
from tarina import lang

from nonebot_plugin_strategy_router import i18n


def catalog(locale):
    path = Path(i18n.__file__).parent / f"{locale}.json"
    return json.loads(path.read_text(encoding="utf-8"))["strategy_router"]


def test_catalog_parity_and_locale_isolation():
    before = lang.current
    en, zh = catalog("en-US"), catalog("zh-CN")

    def fields(data):
        return {
            f"{section}.{key}": {name for _, name, _, _ in Formatter().parse(text) if name}
            for section, group in data.items()
            for key, text in group.items()
        }

    assert fields(zh) == fields(en)
    assert {"en-US", "zh-CN"} <= lang.locales_in("nonebot_plugin_strategy_router")
    for locale, data in (("en-US", en), ("zh-CN", zh)):
        assert i18n.Lang.strategy_router.task.none(locale) == data["task"]["none"]
        assert i18n.msg.plugin.usage(locale) == data["plugin"]["usage"]
    assert lang.current == before


def test_generated_language_files_match_template():
    import ast

    from tarina.lang.model import generate_model
    from tarina.lang.schema import generate_lang_schema

    root = Path(i18n.__file__).parent
    assert ast.dump(ast.parse(generate_model(root))) == ast.dump(
        ast.parse((root / "model.py").read_text(encoding="utf8"))
    )
    schema = generate_lang_schema(root)
    assert json.loads((root / ".lang.schema.json").read_text(encoding="utf8")) == schema
    sections = schema["properties"]["strategy_router"]["properties"]
    assert {k: set(v["properties"]) for k, v in sections.items()} == {k: set(v) for k, v in catalog("en-US").items()}


async def test_alconna_language_switch_applies_to_live_router(router, bot, event):
    from nonebot.message import handle_event
    from nonebot_plugin_alconna.i18n import lang as host_lang

    from nonebot_plugin_strategy_router import on_route

    on_route("demo", "Demo")
    before = host_lang.current
    try:
        for locale in ("zh-CN", "en-US"):
            host_lang.select(locale)
            await handle_event(bot, event(catalog(locale)["words"]["cancel"].split("|")[0]))
            assert bot.send.await_args.kwargs["message"] == catalog(locale)["task"]["idle"]
            assert i18n.t("error.storage") == catalog(locale)["error"]["storage"]
            assert host_lang.current == locale
    finally:
        host_lang.select(before)


@pytest.mark.parametrize("locale", ["en-US", "zh-CN"])
async def test_bilingual_confirmation(router, bot, event, locale):
    from nonebot.message import handle_event

    assert (await router.dispatch(bot, event("forget"), operation="forget")).status == "confirm"
    yes = catalog(locale)["words"]["yes"].split("|")[0]
    await handle_event(bot, event(yes))
    assert bot.send.await_args.kwargs["message"] == i18n.msg.task.forgotten()
    assert not router.extension.calls


def test_no_inline_chinese_in_python():
    for directory in (Path(i18n.__file__).parent.parent, Path(__file__).parent):
        for path in directory.rglob("*.py"):
            assert not re.search(r"[\u3400-\u9fff]", path.read_text(encoding="utf-8")), path
