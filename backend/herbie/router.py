"""Decide whether a message is small talk (no tools) or a job for the tool agent.

Quick rules first, because they're instant and never wrong about the obvious cases. Only
when the rules can't tell do we ask the model for a one-word CHAT/TASK label. An unclear
label means TASK: the agent can chat too, so that's the safe direction.
"""

from __future__ import annotations

import re
from enum import StrEnum

from herbie.llm import ChatModel


class Route(StrEnum):
    CHAT = "chat"
    TASK = "task"


# Anything that looks like a request for an action or a fact only a tool can give.
_TASK_WORDS = (
    r"play|pause|resume|skip|next|previous|prev|song|music|spotify|track|volume|louder|quieter|"
    r"mute|unmute|remind|reminder|timer|alarm|stopwatch|task|tasks|todo|to-do|to do|"
    r"focus|session|pomodoro|study|studied|studying|open|launch|do not disturb|dnd|"
    r"calculate|compute|solve|integrate|derivative|differentiate|simplify|factor|expand|convert|"
    r"how (?:many|much|long)|what(?:'s| is) \d|\d\s*[-+*/^x]\s*\d|\d+\s*%|sqrt|"
    r"complete|finish|tick|delete|remove|cancel|add|schedule|due|deadline|end|stop|start|"
    r"http|www\.|\.com|\.org|\.edu"
)
_TASK = re.compile(rf"\b(?:{_TASK_WORDS})\b|\d\s*[-+*/^]\s*\d|\d\s*%", re.IGNORECASE)

_GREETING = re.compile(
    r"^\s*(?:hi|hey|hello|hiya|yo|sup|howdy|good (?:morning|afternoon|evening|night)|gm|gn|"
    r"thanks?|thank you|thx|ty|cheers|bye|goodbye|see ya|cya|later|ok|okay|cool|nice|great|"
    r"awesome|lol|haha|wow|yay|good job|well done|"
    r"how are you|how(?:'s| is) it going|what(?:'s| is) up|who are you|what are you|"
    r"what(?:'s| is) your name|tell me (?:a|another) (?:joke|fun fact|story|riddle)|"
    r"(?:got|know) any jokes|make me laugh|say something|"
    r"i(?:'m| am) (?:bored|tired|sad|stressed|happy))"
    r"(?:\s+(?:there|herbie|buddy|friend|pal|again|today|so much|a lot|!|\.|,|\?)*)?\s*[!.?]*\s*$",
    re.IGNORECASE,
)
_NAME = re.compile(r"\bherbie\b[,!.?]*", re.IGNORECASE)


def quick_route(text: str) -> Route | None:
    """The obvious cases. ``None`` means 'ask the model'."""
    cleaned = _NAME.sub(" ", text).strip()
    if _TASK.search(cleaned):
        return Route.TASK
    if not cleaned or _GREETING.match(cleaned):
        return Route.CHAT
    return None


_LABEL_PROMPT = (
    "Classify the user's message with ONE word.\n"
    "CHAT = small talk, jokes, opinions, questions about you, general knowledge.\n"
    "TASK = the user wants something done on the laptop (music, tasks, reminders, timers, "
    "focus sessions, opening things, volume, maths, conversions).\n"
    "Reply with exactly one word: CHAT or TASK."
)


def parse_label(text: str) -> Route:
    """First CHAT/TASK word wins; anything else is TASK."""
    match = re.search(r"\b(chat|task)\b", text, re.IGNORECASE)
    if match and match.group(1).lower() == "chat":
        return Route.CHAT
    return Route.TASK


async def route(model: ChatModel, text: str) -> Route:
    quick = quick_route(text)
    if quick is not None:
        return quick
    reply = await model.chat(
        [{"role": "system", "content": _LABEL_PROMPT}, {"role": "user", "content": text}],
        max_tokens=6,
    )
    return parse_label(reply.content)
