"""Loads system constitution and agent instructions from ``config/prompts.yaml``."""

from __future__ import annotations

from stock_pulse.config.loader import get_config


def get_constitution() -> str:
    """Return the shared system constitution defined in ``config/prompts.yaml``."""
    return get_config().prompts.constitution.strip()


def get_agent_instruction(agent_name: str) -> str:
    """Render a specialist agent's full instruction by injecting the system constitution."""
    prompts_cfg = get_config().prompts
    template = prompts_cfg.agents.get(agent_name)
    if not template:
        raise KeyError(f"Instruction template for agent '{agent_name}' not found in config/prompts.yaml")
    return template.format(constitution=prompts_cfg.constitution.strip()).strip()
