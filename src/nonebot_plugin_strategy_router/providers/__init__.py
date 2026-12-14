from functools import cache
from importlib.resources import files

from .base import Provider as Provider


@cache
def instructions() -> str:
    return files(__package__).joinpath("routing.md").read_text(encoding="utf-8").strip()
