import os
import subprocess
import sys
from pathlib import Path

import pytest


@pytest.mark.parametrize(
    "script, mode",
    [
        ("migrate", "disabled"),
        ("startup", "help"),
        ("startup", "both"),
        ("startup", "api_only"),
        ("startup", "mention"),
        ("startup", "gateway"),
        ("startup", "jev"),
    ],
)
def test_fresh_process(tmp_path, script, mode):
    """Isolate NoneBot's global plugin registry, lifecycle hooks and SQLite database."""
    fixture = Path(__file__).parent / "fixtures" / f"{script}.py"
    env = {**os.environ, "PYTHONUTF8": "1", "STRATEGY_ROUTER_ENABLED": "false"}
    if mode in ("gateway", "jev"):
        env.update(
            STRATEGY_ROUTER_EXTENSION="@jev" if mode == "jev" else "@openai",
            STRATEGY_ROUTER_MODEL="model-example",
            STRATEGY_ROUTER_BASEURL="https://routing.example/v1/",
            STRATEGY_ROUTER_KEY="test-only",
            STRATEGY_ROUTER_REASONING_EFFORT="low",
            OPENAI_API_KEY="unrelated",
            STRATEGY_ROUTER_TRUST_ENV="true",
        )
    subprocess.run(
        [sys.executable, str(fixture.resolve()), mode],
        cwd=tmp_path,
        env=env,
        check=True,
        timeout=60,
    )
