"""The assistant's tools. One file per group; this is the only place they're registered.

Adding a tool means adding it to its group's ``TOOLS`` list: the registry built here is the
allow-list, and nothing outside it can be called.
"""

from __future__ import annotations

from herbie.tools import focus, math_tools, spotify, system, tasks, timers
from herbie.tools.base import (
    InvalidToolCall,
    PreparedCall,
    Tool,
    ToolContext,
    ToolError,
    ToolRegistry,
    run_tool,
)

GROUPS = (focus, spotify, tasks, timers, system, math_tools)


def build_registry() -> ToolRegistry:
    return ToolRegistry([tool for group in GROUPS for tool in group.TOOLS])


__all__ = [
    "GROUPS",
    "InvalidToolCall",
    "PreparedCall",
    "Tool",
    "ToolContext",
    "ToolError",
    "ToolRegistry",
    "build_registry",
    "run_tool",
]
