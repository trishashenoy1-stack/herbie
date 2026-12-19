"""Timers and reminders. ``when`` is the user's own words; timeparse resolves it."""

from __future__ import annotations

from herbie.reminders import ReminderAmbiguous, ReminderError, ReminderNotFound
from herbie.timeparse import TimeParseError, parse_when
from herbie.tools.base import (
    Args,
    Confirmation,
    InvalidToolCall,
    Tool,
    ToolContext,
    ToolError,
)


def _when_label(ctx: ToolContext, at) -> str:
    local = at.astimezone(ctx.tz)
    now = ctx.clock().astimezone(ctx.tz)
    clock = f"{local.hour}:{local.minute:02d}"
    if local.date() == now.date():
        return f"at {clock}"
    if (local.date() - now.date()).days == 1:
        return f"tomorrow at {clock}"
    return f"{local.strftime('%a %b ')}{local.day} at {clock}"


def set_timer(ctx: ToolContext, args: Args) -> str:
    try:
        when = parse_when(args["when"], ctx.clock(), ctx.tz)
    except TimeParseError as e:
        raise InvalidToolCall(f"timer_set: when {args['when']!r}: {e}", hint=str(e)) from None
    if when.all_day:  # "monday" with no time: a reminder needs a time of day
        raise InvalidToolCall(
            f"timer_set: when {args['when']!r} has no time", hint="What time should that be?"
        )
    try:
        reminder = ctx.reminders.add(when.at, args.get("message"))
    except ReminderError as e:
        raise ToolError(str(e)) from None
    return (
        f"Reminder #{reminder.id} set for {_when_label(ctx, reminder.fire_at)}: {reminder.message}"
    )


def list_timers(ctx: ToolContext, args: Args) -> str:
    items = ctx.reminders.upcoming()
    if not items:
        return "No timers or reminders are set."
    lines = [f"#{r.id} {_when_label(ctx, r.fire_at)}: {r.message}" for r in items]
    return f"{len(items)} pending:\n" + "\n".join(lines)


def _resolve(ctx: ToolContext, ref: str):
    try:
        return ctx.reminders.resolve(ref)
    except (ReminderNotFound, ReminderAmbiguous) as e:
        raise ToolError(str(e)) from None


def cancel_prepare(ctx: ToolContext, args: Args) -> Confirmation:
    r = _resolve(ctx, args["timer"])
    return Confirmation(f"Cancel the reminder '{r.message}'?", {"timer": str(r.id)})


def cancel(ctx: ToolContext, args: Args) -> str:
    r = _resolve(ctx, args["timer"])
    ctx.reminders.cancel(r.id)
    return f"Cancelled the reminder: {r.message}"


TOOLS = [
    Tool(
        name="timer_set",
        group="timers",
        description=(
            "Set a timer or reminder. when is the user's own words: '10 minutes', "
            "'in 2 hours', 'at 3pm', 'tomorrow 9am'. message is what to say (optional)."
        ),
        properties={"when": {"type": "string"}, "message": {"type": "string"}},
        required=("when",),
        run=set_timer,
    ),
    Tool(
        name="timer_list",
        group="timers",
        readonly=True,
        description="List pending timers and reminders.",
        properties={},
        run=list_timers,
    ),
    Tool(
        name="timer_cancel",
        group="timers",
        description="Cancel a pending timer or reminder.",
        properties={
            "timer": {"type": "string", "description": "part of its message, or its number"}
        },
        required=("timer",),
        run=cancel,
        destructive=True,
        prepare=cancel_prepare,
    ),
]
