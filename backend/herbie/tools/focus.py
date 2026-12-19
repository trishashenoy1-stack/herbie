"""Focus sessions: start, pause/resume/end, and today's total."""

from __future__ import annotations

from herbie.sessions import SessionError, focused_seconds
from herbie.tools.base import Args, Tool, ToolContext, ToolError


def _minutes(seconds: float) -> str:
    m = int(seconds // 60)
    return f"{m // 60} h {m % 60} min" if m >= 60 else f"{m} min"


def start(ctx: ToolContext, args: Args) -> str:
    minutes = args.get("minutes")
    try:
        if args.get("pomodoro"):
            ctx.sessions.start(args.get("subject"), "pomodoro", focus_minutes=minutes)
            focus = minutes or 25
            return f"Started a Pomodoro session ({focus} min focus, 5 min breaks)."
        if minutes:
            ctx.sessions.start(args.get("subject"), "countdown", minutes=minutes)
            return f"Started a {minutes} minute countdown."
        ctx.sessions.start(args.get("subject"), "stopwatch")
    except SessionError as e:
        raise ToolError(str(e)) from None
    return "Started a stopwatch session."


def control(ctx: ToolContext, args: Args) -> str:
    action = args["action"]
    try:
        if action == "pause":
            ctx.sessions.pause()
            return "Paused the session."
        if action == "resume":
            ctx.sessions.resume()
            return "Resumed the session."
        done = ctx.sessions.end()
    except SessionError as e:
        raise ToolError(str(e)) from None
    return f"Ended the session. {_minutes(focused_seconds(done, ctx.clock()))} focused."


def today(ctx: ToolContext, args: Args) -> str:
    status = ctx.stats.today_status()
    streak = ctx.stats.streaks()
    parts = [
        f"Today: {_minutes(status['seconds'])} focused "
        f"(daily goal {status['goal_minutes']} min, "
        f"{'done' if status['goal_met'] else 'not yet'}).",
        f"Streak: {streak.current} day{'s' if streak.current != 1 else ''}.",
    ]
    if ctx.sessions.current(touch=False) is not None:
        parts.append("A session is running now, and it's counted.")
    return " ".join(parts)


TOOLS = [
    Tool(
        name="focus_start",
        group="focus",
        description=(
            "Start a focus/study session. With minutes: a countdown. pomodoro=true: 25/5 "
            "cycles (minutes = focus length). Neither: an open stopwatch."
        ),
        properties={
            "subject": {"type": "string", "description": "what it's for (optional)"},
            "minutes": {"type": "integer", "minimum": 1, "maximum": 1440},
            "pomodoro": {"type": "boolean"},
        },
        run=start,
    ),
    Tool(
        name="focus_control",
        group="focus",
        description="Pause, resume or end the current focus session.",
        properties={"action": {"type": "string", "enum": ["pause", "resume", "end"]}},
        required=("action",),
        run=control,
    ),
    Tool(
        name="focus_today",
        group="focus",
        readonly=True,
        description="How long the user has studied/focused today, plus their streak.",
        properties={},
        run=today,
    ),
]
