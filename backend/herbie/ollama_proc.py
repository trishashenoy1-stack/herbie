"""Start ``ollama serve`` on demand, and stop it again only if Herbie started it.

Only chat needs Ollama. Nothing here may delay or break the backend: every failure is
logged and reported as a status string, and focus, stats, tasks and timers carry on.

If Ollama already answers (the menu-bar app, a terminal, launchd), it isn't ours and is
never stopped. A pid file lets a backend that was killed hard still stop the Ollama it
started on the next run.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

log = logging.getLogger("herbie.ollama")

LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
KNOWN_BINARIES = (
    "/opt/homebrew/bin/ollama",
    "/usr/local/bin/ollama",
    "/Applications/Ollama.app/Contents/Resources/ollama",
)
START_TIMEOUT = 20.0


def find_binary() -> str | None:
    found = shutil.which("ollama")  # the backend may run with a minimal PATH (Herbie.app)
    if found:
        return found
    return next((p for p in KNOWN_BINARIES if os.access(p, os.X_OK)), None)


def is_up(base_url: str, timeout: float = 1.0) -> bool:
    try:
        with urllib.request.urlopen(f"{base_url}/api/version", timeout=timeout):
            return True
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _command_of(pid: int) -> str:
    out = subprocess.run(
        ["ps", "-p", str(pid), "-o", "command="], capture_output=True, text=True, check=False
    )
    return out.stdout.strip()


def _is_ollama_serve(pid: int) -> bool:
    command = _command_of(pid)
    return "ollama" in command and "serve" in command


def log_dir() -> Path:
    return Path.home() / ".herbie" / "logs"


class OllamaProcess:
    def __init__(
        self,
        base_url: str,
        pid_file: Path | None = None,
        *,
        probe: Callable[[str], bool] = is_up,
        binary: Callable[[], str | None] = find_binary,
        spawn: Callable[[list[str], dict[str, str]], int] | None = None,
        is_serve: Callable[[int], bool] = _is_ollama_serve,
        timeout: float = START_TIMEOUT,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.pid_file = pid_file or Path.home() / ".herbie" / "ollama.pid"
        self._probe = probe
        self._binary = binary
        self._spawn = spawn or self._popen
        self._is_serve = is_serve
        self._timeout = timeout
        self.pid: int | None = None  # set only when Herbie started (or adopted) it
        self._closed = False  # stop() was called: don't start (or keep) anything

    @property
    def started_by_us(self) -> bool:
        return self.pid is not None

    def manageable(self) -> bool:
        return (urlparse(self.base_url).hostname or "") in LOCAL_HOSTS

    # -- start --------------------------------------------------------------

    def ensure_running(self) -> str:
        """Blocking. Returns what happened: remote, already_running, adopted, started,
        not_installed or failed."""
        if not self.manageable():
            return "remote"
        self._closed = False
        if self._probe(self.base_url):
            self._adopt_leftover()
            return "adopted" if self.started_by_us else "already_running"
        binary = self._binary()
        if binary is None:
            log.warning("Ollama isn't installed (no `ollama` found); chat will say so.")
            return "not_installed"
        try:
            env = dict(os.environ)
            parsed = urlparse(self.base_url)
            if parsed.port and parsed.port != 11434:
                env["OLLAMA_HOST"] = f"{parsed.hostname}:{parsed.port}"
            self.pid = self._spawn([binary, "serve"], env)
        except OSError as error:
            log.warning("Couldn't start Ollama: %s", error)
            return "failed"
        self._remember()
        deadline = time.monotonic() + self._timeout
        while time.monotonic() < deadline:
            if self._closed:
                break
            if self._probe(self.base_url):
                log.info("Started `ollama serve` (pid %s); I'll stop it when I quit.", self.pid)
                return "started"
            if not self._alive(self.pid):
                break
            time.sleep(0.25)
        log.warning("Ollama didn't come up; chat will say so. See ~/.herbie/logs/ollama.log")
        self.stop()
        return "failed"

    async def start_in_background(self) -> str:
        return await asyncio.to_thread(self.ensure_running)

    @staticmethod
    def _popen(command: list[str], env: dict[str, str]) -> int:
        log_dir().mkdir(parents=True, exist_ok=True)
        with open(log_dir() / "ollama.log", "ab") as out:
            proc = subprocess.Popen(
                command,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=out,
                env=env,
                start_new_session=True,  # its own process group, so we can stop it cleanly
            )
        return proc.pid

    # -- stop ---------------------------------------------------------------

    def stop(self) -> bool:
        """Stop Ollama only if we started it. Returns True if something was stopped."""
        self._closed = True
        pid, self.pid = self.pid, None
        if pid is None:
            return False
        try:
            if self._alive(pid):
                self._signal(pid, signal.SIGTERM)
                deadline = time.monotonic() + 5
                while self._alive(pid) and time.monotonic() < deadline:
                    time.sleep(0.1)
                if self._alive(pid):
                    self._signal(pid, signal.SIGKILL)
        finally:
            with contextlib.suppress(OSError):
                self.pid_file.unlink()
        return True

    # -- helpers ------------------------------------------------------------

    def _remember(self) -> None:
        with contextlib.suppress(OSError):
            self.pid_file.parent.mkdir(parents=True, exist_ok=True)
            self.pid_file.write_text(str(self.pid))

    def _adopt_leftover(self) -> None:
        """A previous Herbie was killed hard: its Ollama is still ours to stop."""
        try:
            pid = int(self.pid_file.read_text().strip())
        except (OSError, ValueError):
            return
        if self._alive(pid) and self._is_serve(pid):
            self.pid = pid
        else:
            with contextlib.suppress(OSError):
                self.pid_file.unlink()

    @staticmethod
    def _alive(pid: int | None) -> bool:
        if pid is None:
            return False
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            return True
        return True

    @staticmethod
    def _signal(pid: int, sig: int) -> None:
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(pid, sig)  # we made it a group leader
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.kill(pid, sig)
