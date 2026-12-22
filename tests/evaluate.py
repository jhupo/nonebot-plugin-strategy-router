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
            if action == "resume":
                continue
            options[label] = RouteCandidate(group=skill, description=SKILLS[skill], action=action)
        raw_state = {k: v for k, v in group["state"].items() if k in ("summary", "status", "history")}
        if raw_state.get("status") == "waiting_input":
            raw_state["status"] = "active"
        for text, wanted, *attachments in group["cases"]:
            if wanted not in options and wanted not in {"ambiguous", "no_match"}:
                continue
            state = RouteState(text=text, attachments=attachments[0] if attachments else (), **raw_state)
            yield state, options, wanted


def image_cases():
    options = {
        f"support:{action}": RouteCandidate(group="support", description="Diagnose software errors.", action=action)
        for action in ("new", "continue")
    }
    for file, text, status, wanted in (
        ("python", "What is wrong here?", "completed", "support:new"),
        ("postgres", "Same problem after step two", "active", "support:continue"),
        ("postgres", "", "active", "support:continue"),
        ("menu", "", "active", "no_match"),
    ):
        state = RouteState(
            text=text,
            attachments=("image",),
            status=status,
            summary="PostgreSQL connection refused on localhost port 5432",
        )
        data = (Path(__file__).parent / "fixtures" / f"{file}.png").read_bytes()
        yield state, options, wanted, (("image/png", data),)


def live_config():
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
    return backend, config


async def test_live_routing():
    backend, config = live_config()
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


def batch_cases():
    from nonebot_plugin_strategy_router import BatchCandidate, BatchMessage, BatchRequest

    samples = [
        (
            [("u1", "Weather forecast for"), ("u2", "Thanks!"), ("u1", "Hangzhou tomorrow?")],
            {(("m1", "m3"), "weather")},
            {"m2"},
            set(),
        ),
        (
            [("u1", "Analyze our Q3 sales figures"), ("u2", "Will it rain in Paris?")],
            {(("m1",), "sales"), (("m2",), "weather")},
            set(),
            set(),
        ),
        ([("u1", "Please analyze our sales for"), ("u2", "Good night!")], set(), {"m2"}, {"m1"}),
        (
            [("u1", "Will it snow in Oslo?"), ("u1", "Compare Q1 and Q2 sales.")],
            {(("m1",), "weather"), (("m2",), "sales")},
            set(),
            set(),
        ),
    ]
    for index, (lines, wanted, ignored, deferred) in enumerate(samples):
        for reverse in (False, True):
            candidates, labels, messages = {}, {}, []
            for actor in dict.fromkeys(a for a, _ in lines):
                for skill in sorted(SKILLS, reverse=reverse):
                    key = f"c{len(labels) + 1}"
                    labels[key] = skill
                    candidates[key] = BatchCandidate(actor=actor, batch=True, group=key, description=SKILLS[skill])
            for i, (actor, text) in enumerate(lines):
                messages.append(
                    BatchMessage(
                        id=f"m{i + 1}",
                        actor=actor,
                        text=text,
                        offset_ms=100 * i,
                        attachments=(),
                        options=tuple(k for k, c in candidates.items() if c.actor == actor),
                    )
                )
            yield (
                index,
                BatchRequest(messages=tuple(messages), candidates=candidates),
                labels,
                (wanted, ignored, deferred),
            )


async def test_live_batch():
    if os.getenv("ROUTER_EVAL_PROVIDER") != "openai" or os.getenv("ROUTER_EVAL_BATCH") != "1":
        pytest.skip("Opt in to synthetic batch scoring separately")
    from nonebot_plugin_strategy_router.builtins.extensions.openai import OpenAIExtension

    _, config = live_config()
    provider = OpenAIExtension(config)
    scores = Counter()
    predictions = {}
    try:
        await provider.on_startup()
        for index, request, labels, expected in batch_cases():
            result = await provider.select_batch(request)
            result.validate_partition(request)
            groups = {(tuple(sorted(s.messages)), labels[s.key]) for s in result.selections}
            actual = (groups, set(result.ignored), set(result.deferred))
            scores["requests"] += 1
            scores["exact"] += actual == expected
            scores["order_changes"] += predictions.setdefault(index, actual) != actual
            scores["chatter_selected"] += sum(bool(set(ids) & expected[1]) for ids, _ in groups)
            scores["missed_groups"] += len(expected[0] - groups)
    finally:
        await provider.on_shutdown()
    print(json.dumps({"model": config.strategy_router_model, **scores}))
    assert scores["exact"] == scores["requests"]
