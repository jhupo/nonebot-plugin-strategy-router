"""Explicit pytest target for live scoring. Never collected by the default suite."""

import json
import os
from collections import Counter
from pathlib import Path

import pytest

from nonebot_plugin_strategy_router import Config, ExtensionError, RouteCandidate, RouteState

SKILLS = {"weather": "Provide weather forecasts.", "sales": "Analyze sales results and reports."}


def cases():
    path = Path(__file__).parent / "fixtures" / "multiturn.json"
    for group in json.loads(path.read_text("utf-8-sig")):
        options = {}
        for label in group["options"]:
            skill, action = label.split(":")
            notes = {}
            if action == "resume":
                notes = dict(
                    summary="Q4 sales analysis",
                    question="Upload your sales workbook",
                    expected=("file",),
                    waiting_input=True,
                )
            options[label] = RouteCandidate(group=skill, description=SKILLS[skill], action=action, **notes)
        for text, wanted, *attachments in group["cases"]:
            state = RouteState(text=text, attachments=attachments[0] if attachments else (), **group["state"])
            yield state, options, wanted


def image_cases():
    options = {
        f"support:{action}": RouteCandidate(group="support", description="Diagnose software errors.", action=action)
        for action in ("new", "continue")
    }
    for file, text, status, wanted in (
        ("python", "What is wrong here?", "completed", "support:new"),
        ("postgres", "Same problem after step two", "active", "support:continue"),
        ("postgres", "", "waiting_input", "support:continue"),
        ("menu", "", "waiting_input", "no_match"),
    ):
        state = RouteState(
            text=text,
            attachments=("image",),
            status=status,
            summary="PostgreSQL connection refused on localhost port 5432",
            question="Please upload the connection error" if status == "waiting_input" else "",
            expected=("image",) if status == "waiting_input" else (),
        )
        data = (Path(__file__).parent / "fixtures" / f"{file}.png").read_bytes()
        yield state, options, wanted, (("image/png", data),)


async def test_live_routing():
    backend = os.getenv("ROUTER_EVAL_PROVIDER")
    if backend not in {"openai", "jev"}:
        pytest.skip("Set ROUTER_EVAL_PROVIDER and ROUTER_EVAL_KEY to opt in")
    settings = {
        f"strategy_router_{key}": os.environ[f"ROUTER_EVAL_{key.upper()}"]
        for key in ("model", "baseurl", "reasoning_effort")
        if f"ROUTER_EVAL_{key.upper()}" in os.environ
    }
    config = Config(
        strategy_router_extension="@" + backend,
        strategy_router_key=os.environ["ROUTER_EVAL_KEY"],
        **settings,
    )
    from nonebot_plugin_strategy_router import RouteRequest
    from nonebot_plugin_strategy_router.builtins.extensions.jev import JevExtension
    from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension

    provider = (OpenAIExtension if backend == "openai" else JevExtension)(config)
    expected, correct, outcomes = Counter(), Counter(), Counter()
    changes = 0
    try:
        await provider.on_startup()
        samples = [(state, options, wanted, ()) for state, options, wanted in cases()]
        if os.getenv("ROUTER_EVAL_IMAGES") == "1":
            samples.extend(image_cases())
        for index, (state, options, wanted, images) in enumerate(samples, 1):
            predictions = []
            for order in (list(options), list(reversed(options))):
                labels = {f"c{i}": name for i, name in enumerate(order, 1)}
                try:
                    decision = await provider.select(
                        RouteRequest(state=state, images=images, candidates={k: options[v] for k, v in labels.items()})
                    )
                    actual = labels[decision.key] if decision.key else decision.status
                except ExtensionError:
                    actual = "extension_error"
                predictions.append(actual)
                group = wanted.split(":")[-1]
                expected[group] += 1
                outcomes[actual.split(":")[-1]] += 1
                if actual == wanted:
                    correct[group] += 1
                else:
                    print(f"case={index} expected={wanted} actual={actual}")
            changes += predictions[0] != predictions[1]
    finally:
        await provider.on_shutdown()
    print(
        json.dumps(
            {
                "provider": backend,
                "model": config.strategy_router_model,
                "requests": expected.total(),
                "correct": correct,
                "expected": expected,
                "outcomes": outcomes,
                "order_changes": changes,
            }
        )
    )
    assert expected and not outcomes["extension_error"]
