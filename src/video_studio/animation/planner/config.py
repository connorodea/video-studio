"""Fixed settings for the planner. Values here are contract values, not tunables."""

from __future__ import annotations

from pathlib import Path

PROJECT_ID = "proj_g5Rl9ogUI9VziduOr2slLeDg"
AGENT_NAME = "Faceless YouTube Content Planning Assistant"
DEFAULT_MESSAGE = "Plan a 10-minute short_reflection video about letting go of control."

DEFINITION_PATH = Path(__file__).with_name("agent_definition.json")
CACHE_PATH = Path.home() / ".config" / "animationunlimited" / "planner_agent.json"
PLANS_DIR = Path("out") / "plans"

# The agent makes only local function calls and web searches; it never runs commands
# or touches files, so no sandbox is needed. See docs/PLANNER.md.
ENVIRONMENT = {"type": "none"}

MODEL_OVERRIDE_ENV = "AU_PLANNER_MODEL"
