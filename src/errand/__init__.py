"""errand: give it a goal and a start page; it browses one typed action at a time and stops
only when the page proves the goal is done."""

from errand.actions import Action, Click, Done, Navigate, Scroll, Type
from errand.agent import AgentConfig, RunResult, run_agent

__all__ = [
    "Action",
    "AgentConfig",
    "Click",
    "Done",
    "Navigate",
    "RunResult",
    "Scroll",
    "Type",
    "run_agent",
]
__version__ = "0.1.0"
