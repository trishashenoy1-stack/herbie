"""Tiny CLI for testing the backend without a frontend. It talks to the running server.

herbie serve                          # run the backend on 127.0.0.1:8765
herbie start "ODE problem set" 50     # 50-minute countdown
herbie start "Reading" --pomodoro     # 25/5 Pomodoro (--focus / --break to change)
herbie start "Lab report"             # open-ended stopwatch
herbie pause | resume | status | end
herbie recover resume|close           # after a crash
herbie chat "pause the music"         # talk to H.E.R.B.I.E. (needs Ollama; asks before deleting)
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

from herbie.api import HOST, PORT


def base_url() -> str:
    return os.environ.get("HERBIE_URL", f"http://{HOST}:{PORT}")


class CliError(Exception):
    pass


CHAT_TIMEOUT = 120  # a cold local model can take a while to load


def request(
    method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 5
) -> dict[str, Any]:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(
        base_url() + path, data=data, method=method, headers={"Content-Type": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read()).get("detail", e.reason)
        except ValueError:
            detail = e.reason
        if isinstance(detail, list):  # pydantic validation errors
            detail = "; ".join(d.get("msg", str(d)) for d in detail)
        raise CliError(str(detail)) from None
    except urllib.error.URLError:
        raise CliError(
            f"Can't reach H.E.R.B.I.E. at {base_url()}. Is `herbie serve` running?"
        ) from None


def fmt_duration(seconds: float) -> str:
    s = int(seconds)
    h, rem = divmod(s, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def describe(session: dict[str, Any] | None) -> str:
    if session is None:
        return "No active session."
    mode = session["mode"]
    if mode == "countdown":
        mode = f"countdown {session['target_minutes']} min"
    elif mode == "pomodoro":
        p = session["pomodoro"]
        mode = f"pomodoro {p['focus_minutes']}/{p['break_minutes']}"
    lines = [
        f"[{session['status']}] {session['subject']} ({mode})",
        f"  focused {fmt_duration(session['focused_seconds'])}"
        f" · paused {fmt_duration(session['paused_seconds'])}"
        f" · elapsed {fmt_duration(session['elapsed_seconds'])}",
    ]
    if session["remaining_seconds"] is not None and session["ended_at"] is None:
        lines.append(f"  {fmt_duration(session['remaining_seconds'])} left")
    if session["pomodoro"] and session["ended_at"] is None:
        p = session["pomodoro"]
        lines.append(
            f"  cycle {p['cycle']}, {p['phase']}: "
            f"{fmt_duration(p['phase_remaining_seconds'])} left in this phase"
        )
    if session["status"] == "interrupted":
        lines.append(
            "  H.E.R.B.I.E. was closed mid-session. The gap isn't counted.\n"
            "  Run `herbie recover resume` to keep going or `herbie recover close` to end it."
        )
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="herbie", description="H.E.R.B.I.E. focus sessions")
    sub = parser.add_subparsers(dest="command", required=True)

    p_serve = sub.add_parser("serve", help="run the backend on 127.0.0.1")
    p_serve.add_argument("--port", type=int, default=PORT)

    p_start = sub.add_parser("start", help="start a session")
    p_start.add_argument("subject")
    p_start.add_argument("minutes", type=int, nargs="?", help="countdown length in minutes")
    p_start.add_argument("--pomodoro", action="store_true")
    p_start.add_argument("--focus", type=int, help="pomodoro focus minutes (default 25)")
    p_start.add_argument("--break", dest="break_", type=int, help="pomodoro break minutes (5)")

    for name in ("pause", "resume", "end", "status"):
        sub.add_parser(name)

    p_chat = sub.add_parser("chat", help="talk to H.E.R.B.I.E. (local Ollama model)")
    p_chat.add_argument("message", nargs="+")

    p_rec = sub.add_parser("recover", help="resume or close a session interrupted by a crash")
    p_rec.add_argument("action", choices=["resume", "close"])
    return parser


def start_payload(args: argparse.Namespace) -> dict[str, Any]:
    if args.pomodoro:
        if args.minutes is not None:
            raise CliError("Use --focus/--break with --pomodoro, not minutes.")
        return {
            "subject": args.subject,
            "mode": "pomodoro",
            "focus_minutes": args.focus,
            "break_minutes": args.break_,
        }
    if args.focus is not None or args.break_ is not None:
        raise CliError("--focus/--break only apply with --pomodoro.")
    if args.minutes is not None:
        return {"subject": args.subject, "mode": "countdown", "minutes": args.minutes}
    return {"subject": args.subject, "mode": "stopwatch"}


def ask_yes_no(prompt: str) -> bool:
    if not sys.stdin.isatty():
        return False  # never confirm a deletion nobody answered
    return input(f"{prompt} [y/N] ").strip().lower() in ("y", "yes")


def chat(message: str) -> str:
    """One chat turn. A destructive request is confirmed here, in the terminal."""
    result = request("POST", "/chat", {"message": message}, CHAT_TIMEOUT)
    if result.get("kind") == "confirm" and result.get("confirm"):
        confirm = result["confirm"]
        approve = ask_yes_no(confirm["prompt"])
        body = {"id": confirm["id"], "approve": approve}
        result = request("POST", "/chat/confirm", body, CHAT_TIMEOUT)
    return result["reply"]


def run(argv: list[str] | None = None) -> str:
    args = build_parser().parse_args(argv)
    match args.command:
        case "serve":
            from herbie.api import serve

            serve(args.port)
            return ""
        case "start":
            return describe(request("POST", "/session/start", start_payload(args))["session"])
        case "pause" | "resume":
            return describe(request("POST", f"/session/{args.command}")["session"])
        case "end":
            s = request("POST", "/session/end")["session"]
            return f"Done! {fmt_duration(s['focused_seconds'])} focused on {s['subject']}.\n" + (
                describe(s)
            )
        case "status":
            return describe(request("GET", "/session/current")["session"])
        case "chat":
            return chat(" ".join(args.message))
        case "recover":
            body = {"action": args.action}
            return describe(request("POST", "/session/recovery", body)["session"])
    raise AssertionError(args.command)


def main(argv: list[str] | None = None) -> None:
    try:
        out = run(argv)
    except CliError as e:
        print(f"herbie: {e}", file=sys.stderr)
        sys.exit(1)
    if out:
        print(out)


if __name__ == "__main__":
    main()
