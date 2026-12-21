"""Small compatibility layer so the API core can run without CLI frontend packages.

`rich`, `typer`, and `prompt_toolkit` are optional for the HTTP API. They are
only needed for the terminal CLI experience, but some shared modules import
them for display/prompt helpers. These fallbacks keep the import graph working
and provide plain-text/no-op behavior when the packages are absent.
"""

from __future__ import annotations

import sys
from typing import Any, Optional


class PlainConsole:
    """Minimal Console replacement with the methods used by shared helpers."""

    def __init__(self, file: Any = None, **kwargs: Any) -> None:
        self.file = file or sys.stdout
        self.width = 80
        self.height = 24
        self.is_terminal = False
        self._kwargs = kwargs

    def print(self, *objects: Any, **kwargs: Any) -> None:
        if not objects:
            return
        try:
            print(*objects, file=self.file)
        except Exception:
            pass

    def log(self, *objects: Any, **kwargs: Any) -> None:
        self.print(*objects, **kwargs)

    def rule(self, title: str = "", **kwargs: Any) -> None:
        if title:
            self.print(str(title))

    def clear(self) -> None:
        return None

    def status(self, *args: Any, **kwargs: Any):
        from contextlib import contextmanager

        @contextmanager
        def _ctx():
            yield self
        return _ctx()


def plain_console(file: Any = None) -> PlainConsole:
    return PlainConsole(file=file)


def confirm_ask(prompt: str, *, default: bool = False, **kwargs: Any) -> bool:
    try:
        from rich.prompt import Confirm

        return bool(Confirm.ask(prompt, default=default, **kwargs))
    except Exception:
        pass
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return bool(default)
        answer = input(f"{prompt} [y/n]: ").strip().lower()
        if not answer:
            return bool(default)
        return answer in {"y", "yes", "1", "true"}
    except Exception:
        return bool(default)


def prompt_ask(prompt: str, *, default: Any = "", **kwargs: Any) -> Any:
    try:
        from rich.prompt import Prompt

        return Prompt.ask(prompt, default=default, **kwargs)
    except Exception:
        pass
    try:
        if not sys.stdin or not sys.stdin.isatty():
            return default
        suffix = f" [{default}]" if default not in (None, "") else ""
        answer = input(f"{prompt}{suffix}: ")
        return answer if answer else default
    except Exception:
        return default


def rich_available() -> bool:
    try:
        import importlib.util

        return importlib.util.find_spec("rich") is not None
    except Exception:
        return False
