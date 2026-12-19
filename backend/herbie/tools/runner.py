"""The only way tools touch the operating system: a fixed set of programs, no shell.

Every call is ``argv`` for ``subprocess`` (never a shell string), and the program must be on
``ALLOWED_PROGRAMS``. Tools pass fixed scripts or validated values; the model never supplies
a command.
"""

from __future__ import annotations

import asyncio
import contextlib
from dataclasses import dataclass
from typing import Protocol

ALLOWED_PROGRAMS = frozenset({"osascript", "open", "shortcuts"})
COMMAND_TIMEOUT = 10.0


class CommandFailed(Exception):
    """A command ran but failed or timed out. ``str(e)`` is a short, user-safe reason."""


@dataclass(frozen=True)
class CommandResult:
    code: int
    out: str
    err: str


class Runner(Protocol):
    async def run(self, argv: list[str]) -> CommandResult: ...


async def osascript(runner: Runner, script: str) -> str:
    """Run one fixed AppleScript and return its output (raises CommandFailed on error)."""
    result = await runner.run(["osascript", "-e", script])
    if result.code != 0:
        raise CommandFailed(result.err.strip().splitlines()[-1] if result.err.strip() else "failed")
    return result.out.strip()


class SubprocessRunner:
    async def run(self, argv: list[str]) -> CommandResult:
        if not argv or argv[0] not in ALLOWED_PROGRAMS:
            raise CommandFailed(f"program not allowed: {argv[:1]}")
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError as e:
            raise CommandFailed(f"{argv[0]} isn't available") from e
        try:
            out, err = await asyncio.wait_for(proc.communicate(), COMMAND_TIMEOUT)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            raise CommandFailed("it took too long") from None
        return CommandResult(proc.returncode or 0, out.decode(), err.decode())
