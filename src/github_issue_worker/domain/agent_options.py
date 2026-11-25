"""The model names and effort levels each agent kind accepts (F14.21).

Both are the vendors' own: Claude Code 2.1.332 documents ``--effort <level>`` with the levels below
and the model aliases in ``claude --help``; Codex 0.160.0 takes ``model_reasoning_effort`` with
the levels of its configuration and lists its models with the reasoning levels each supports in its
own model cache; the Copilot CLI documents ``--reasoning-effort <level>`` with the levels below
in ``copilot --help``. The model lists are suggestions only: any name the agent accepts may be
typed.
"""

from __future__ import annotations

_EFFORT_LEVELS: dict[str, tuple[str, ...]] = {
    "claude": ("low", "medium", "high", "xhigh", "max"),
    "codex": ("minimal", "low", "medium", "high", "xhigh", "max", "ultra"),
    "copilot": ("none", "minimal", "low", "medium", "high", "xhigh", "max"),
}

_KNOWN_MODELS: dict[str, tuple[str, ...]] = {
    "claude": ("fable", "opus", "sonnet", "haiku"),
    "codex": (
        "gpt-6.1-sol",
        "gpt-6.1-terra",
        "gpt-6-astra",
        "gpt-6-sol",
        "gpt-6-luna",
        "gpt-5.6-sol",
        "gpt-5.6-terra",
        "gpt-5.6-luna",
    ),
}


def effort_levels(agent: str) -> tuple[str, ...]:
    """The effort levels ``agent`` accepts, lowest first; empty when it has no such option."""
    return _EFFORT_LEVELS.get(agent, ())


def known_models(agent: str) -> tuple[str, ...]:
    """Model names ``agent`` is known to accept, to suggest; empty when none are known."""
    return _KNOWN_MODELS.get(agent, ())
