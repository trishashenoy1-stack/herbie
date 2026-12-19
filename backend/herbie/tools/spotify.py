"""Spotify, through AppleScript (osascript). No API key. Fixed scripts only.

``tell application "Spotify"`` would *launch* Spotify, so every script first checks that
it's running and says so if not.
"""

from __future__ import annotations

from herbie.tools.base import Args, Tool, ToolContext, ToolError
from herbie.tools.runner import CommandFailed, osascript

NOT_OPEN = "Spotify isn't open. Open it first, then ask again."

_COMMANDS = {
    "play": "play",
    "pause": "pause",
    "toggle": "playpause",
    "next": "next track",
    "previous": "previous track",
}
_DONE = {
    "play": "Playing.",
    "pause": "Paused the music.",
    "toggle": "Toggled play/pause.",
    "next": "Skipped to the next track.",
    "previous": "Back to the previous track.",
}


async def _spotify(ctx: ToolContext, command: str) -> str:
    """Run one command inside a guarded ``tell application "Spotify"`` block."""
    script = (
        'if application "Spotify" is not running then return "NOT_RUNNING"\n'
        f'tell application "Spotify"\n{command}\nend tell'
    )
    try:
        out = await osascript(ctx.runner, script)
    except CommandFailed as e:
        raise ToolError(f"I couldn't reach Spotify ({e}).") from None
    if out == "NOT_RUNNING":
        raise ToolError(NOT_OPEN)
    return out


async def control(ctx: ToolContext, args: Args) -> str:
    action = args["action"]
    await _spotify(ctx, _COMMANDS[action])
    return _DONE[action]


async def volume(ctx: ToolContext, args: Args) -> str:
    level = int(args["level"])
    await _spotify(ctx, f"set sound volume to {level}")
    return f"Spotify volume set to {level}."


async def now_playing(ctx: ToolContext, args: Args) -> str:
    out = await _spotify(
        ctx,
        "set st to player state as string\n"
        'if st is "stopped" then return "stopped"\n'
        "return st & linefeed & (name of current track) & linefeed & (artist of current track)",
    )
    if out == "stopped":
        return "Nothing is playing."
    parts = out.split("\n")
    if len(parts) < 3:
        return "I couldn't tell what's playing."
    state, track, artist = parts[0], parts[1], "\n".join(parts[2:])
    return f"{'Playing' if state == 'playing' else 'Paused on'}: {track} by {artist}."


TOOLS = [
    Tool(
        name="spotify_control",
        group="spotify",
        description="Control Spotify: play, pause, toggle, next track, previous track.",
        properties={"action": {"type": "string", "enum": list(_COMMANDS)}},
        required=("action",),
        run=control,
    ),
    Tool(
        name="spotify_volume",
        group="spotify",
        description="Set Spotify's volume, 0 to 100.",
        properties={"level": {"type": "integer", "minimum": 0, "maximum": 100}},
        required=("level",),
        run=volume,
    ),
    Tool(
        name="spotify_now_playing",
        group="spotify",
        readonly=True,
        description="What song is playing on Spotify right now.",
        properties={},
        run=now_playing,
    ),
]
