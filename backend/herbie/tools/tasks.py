"""To-do list tools."""

from __future__ import annotations

from herbie.timeparse import TimeParseError, parse_when
from herbie.todo import TaskAmbiguous, TaskError, TaskNotFound
from herbie.tools.base import (
    Args,
    Confirmation,
    InvalidToolCall,
    Tool,
    ToolContext,
    ToolError,
)


def add(ctx: ToolContext, args: Args) -> str:
    due = None
    if "due" in args:
        try:
            due = parse_when(args["due"], ctx.clock(), ctx.tz)
        except TimeParseError as e:
            # The model gave something we can't read: ask the user, don't guess a date.
            raise InvalidToolCall(f"task_add: due {args['due']!r}: {e}", hint=str(e)) from None
    try:
        task = ctx.tasks.add(args["title"], due)
    except TaskError as e:
        raise ToolError(str(e)) from None
    return f"Added task #{task.id}: {ctx.tasks.describe(task)}."


def list_tasks(ctx: ToolContext, args: Args) -> str:
    status = args.get("status", "open")
    tasks = ctx.tasks.list(status)
    if not tasks:
        return {"open": "No open tasks.", "done": "No finished tasks.", "all": "No tasks."}[status]
    lines = [f"#{t.id} {ctx.tasks.describe(t)}{' [done]' if t.done else ''}" for t in tasks]
    return f"{len(tasks)} task{'s' if len(tasks) != 1 else ''}:\n" + "\n".join(lines)


def _resolve(ctx: ToolContext, ref: str, include_done: bool = False):
    try:
        return ctx.tasks.resolve(ref, include_done=include_done)
    except (TaskNotFound, TaskAmbiguous) as e:
        raise ToolError(str(e)) from None


def complete(ctx: ToolContext, args: Args) -> str:
    task = _resolve(ctx, args["task"])
    if task.done:
        return f"'{task.title}' was already done."
    ctx.tasks.set_done(task.id)
    return f"Ticked off: {task.title}."


def delete_prepare(ctx: ToolContext, args: Args) -> Confirmation:
    task = _resolve(ctx, args["task"], include_done=True)
    return Confirmation(f"Delete the task '{task.title}'?", {"task": str(task.id)})


def delete(ctx: ToolContext, args: Args) -> str:
    task = _resolve(ctx, args["task"], include_done=True)
    ctx.tasks.delete(task.id)
    return f"Deleted the task: {task.title}."


_REF = {"type": "string", "description": "part of the task's title, or its number"}

TOOLS = [
    Tool(
        name="task_add",
        group="tasks",
        description=(
            "Add a to-do. due is optional and is the user's own words, like 'monday', "
            "'tomorrow 5pm' or '2026-12-21'."
        ),
        properties={
            "title": {"type": "string"},
            "due": {"type": "string"},
        },
        required=("title",),
        run=add,
    ),
    Tool(
        name="task_list",
        group="tasks",
        readonly=True,
        description="List the user's to-dos (open ones unless asked otherwise).",
        properties={"status": {"type": "string", "enum": ["open", "done", "all"]}},
        run=list_tasks,
    ),
    Tool(
        name="task_complete",
        group="tasks",
        description="Tick off (complete) a to-do.",
        properties={"task": _REF},
        required=("task",),
        run=complete,
    ),
    Tool(
        name="task_delete",
        group="tasks",
        description="Delete a to-do for good.",
        properties={"task": _REF},
        required=("task",),
        run=delete,
        destructive=True,
        prepare=delete_prepare,
    ),
]
