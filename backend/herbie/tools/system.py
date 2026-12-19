"""System tools: open things, volume, Do Not Disturb. Fixed commands, validated inputs."""

from __future__ import annotations

import re
from pathlib import Path

from herbie.tools.base import Args, InvalidToolCall, Tool, ToolContext, ToolError
from herbie.tools.runner import CommandFailed, osascript

# Documents and media only. Anything that could *run* (.command, .sh, .app, .pkg, .scpt,
# .py ...) is refused: opening a file hands it to macOS, and that must never mean code.
OPENABLE_EXTENSIONS = frozenset(
    [
        ".pdf",
        ".txt",
        ".md",
        ".rtf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".pages",
        ".numbers",
        ".key",
        ".csv",
        ".tsv",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".heic",
        ".webp",
        ".svg",
        ".mp3",
        ".m4a",
        ".wav",
        ".aac",
        ".flac",
        ".mp4",
        ".mov",
        ".m4v",
        ".mkv",
        ".epub",
        ".tex",
        ".ipynb",
    ]
)

DND_ON_SHORTCUT = "Herbie DND On"
DND_OFF_SHORTCUT = "Herbie DND Off"

_DOMAIN = re.compile(r"^(?:www\.)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/?#]\S*)?$", re.I)
_APP_NAME = re.compile(r"^[\w .+&'()-]{1,60}$")


def default_app_dirs() -> tuple[Path, ...]:
    return (
        Path("/Applications"),
        Path("/Applications/Utilities"),
        Path("/System/Applications"),
        Path("/System/Applications/Utilities"),
        Path.home() / "Applications",
    )


def find_app(name: str, dirs: tuple[Path, ...]) -> Path:
    """Locate an installed .app by name: exact first, then a single partial match."""
    found: dict[str, Path] = {}
    for d in dirs:
        try:
            for entry in d.iterdir():
                if entry.suffix == ".app" and entry.is_dir():
                    found.setdefault(entry.stem.casefold(), entry)
        except OSError:
            continue
    needle = name.casefold().removesuffix(".app").strip()
    if needle in found:
        return found[needle]
    partial = [p for stem, p in found.items() if needle in stem]
    if len(partial) == 1:
        return partial[0]
    if partial:
        names = ", ".join(sorted(p.stem for p in partial)[:5])
        raise ToolError(f"Which app did you mean: {names}?")
    raise ToolError(f"I can't find an app called '{name}'.")


async def open_target(ctx: ToolContext, args: Args) -> str:
    target: str = args["target"]
    argv: list[str]

    if "://" in target:
        if not target.lower().startswith(("http://", "https://")):
            raise ToolError("I only open web links (http or https).")
        argv, what = ["open", target], "the link"
    elif (
        _DOMAIN.match(target) and f".{target.rsplit('.', 1)[-1].lower()}" not in OPENABLE_EXTENSIONS
    ):
        argv, what = ["open", "https://" + target], f"https://{target}"
    elif target.startswith(("/", "~")):
        path = Path(target).expanduser().resolve()
        if not path.exists():
            raise ToolError(f"There's nothing at {target}.")
        if path.is_dir():
            if path.suffix == ".app":
                raise ToolError("To open an app, tell me its name.")
        elif path.suffix.lower() not in OPENABLE_EXTENSIONS:
            raise ToolError(
                "I only open documents, images, audio and video, not that kind of file."
            )
        argv, what = ["open", str(path)], path.name
    else:
        if not _APP_NAME.match(target):
            raise ToolError("I can't open that.")
        app = find_app(target, ctx.app_dirs or default_app_dirs())
        argv, what = ["open", str(app)], app.stem

    try:
        result = await ctx.runner.run(argv)
    except CommandFailed as e:
        raise ToolError(f"I couldn't open it ({e}).") from None
    if result.code != 0:
        raise ToolError("macOS wouldn't open it.")
    return f"Opened {what}."


def _volume_check(args: Args) -> None:
    if args.get("action") == "set" and "level" not in args:
        raise InvalidToolCall("system_volume: 'set' needs a level", hint="What volume, 0 to 100?")
    if args.get("action") != "set" and "level" in args:
        raise InvalidToolCall("system_volume: level only goes with 'set'")


async def volume(ctx: ToolContext, args: Args) -> str:
    action = args["action"]
    try:
        if action == "mute":
            await osascript(ctx.runner, "set volume output muted true")
            return "Muted."
        if action == "unmute":
            await osascript(ctx.runner, "set volume output muted false")
            return "Unmuted."
        if action == "set":
            level = int(args["level"])
        else:
            current = int(await osascript(ctx.runner, "output volume of (get volume settings)"))
            level = max(0, min(100, current + (10 if action == "up" else -10)))
        await osascript(ctx.runner, f"set volume output volume {level}")
    except (CommandFailed, ValueError) as e:
        raise ToolError(f"I couldn't change the volume ({e}).") from None
    return f"Volume set to {level}."


async def dnd(ctx: ToolContext, args: Args) -> str:
    """Do Not Disturb has no scripting interface: it runs a Shortcut the user creates once."""
    name = DND_ON_SHORTCUT if args["on"] else DND_OFF_SHORTCUT
    try:
        listing = await ctx.runner.run(["shortcuts", "list"])
        if name not in listing.out.splitlines():
            raise ToolError(
                f"I need a Shortcut named '{name}' (Shortcuts app > new shortcut > Set Focus: "
                f"Do Not Disturb {'on' if args['on'] else 'off'}). Make it once and I can do this."
            )
        result = await ctx.runner.run(["shortcuts", "run", name])
    except CommandFailed as e:
        raise ToolError(f"I couldn't run the Shortcut ({e}).") from None
    if result.code != 0:
        raise ToolError("The Shortcut didn't run.")
    return "Do Not Disturb is on." if args["on"] else "Do Not Disturb is off."


TOOLS = [
    Tool(
        name="system_open",
        group="system",
        description=("Open an app by name (like 'Safari'), a web link, or a document/folder path."),
        properties={"target": {"type": "string"}},
        required=("target",),
        run=open_target,
    ),
    Tool(
        name="system_volume",
        group="system",
        description="Mac output volume: set (with level 0-100), up, down, mute, unmute.",
        properties={
            "action": {"type": "string", "enum": ["set", "up", "down", "mute", "unmute"]},
            "level": {"type": "integer", "minimum": 0, "maximum": 100},
        },
        required=("action",),
        run=volume,
        check=_volume_check,
    ),
    Tool(
        name="system_dnd",
        group="system",
        description="Turn Do Not Disturb on or off.",
        properties={"on": {"type": "boolean"}},
        required=("on",),
        run=dnd,
    ),
]
