"""Composition root: assembles skills, tools, hooks, budget and gateway around the agent loop."""

from pathlib import Path

import httpx

from triage.agent import run_agent
from triage.config import Settings
from triage.llm import LLM, GatewayLLM
from triage.models import RunBudget, RunResult
from triage.skills import SkillError, load_skills, skill_bodies, skill_index
from triage.standard_hooks import standard_hooks
from triage.tools import build_registry


def run_triage(
    root: Path,
    *,
    llm: LLM,
    skills_dir: Path,
    skills_enabled: bool,
    runs_dir: Path,
    budget: RunBudget,
    tool_call_limit: int,
    load_skill_call_limit: int,
    tool_result_max_chars: int,
) -> RunResult:
    """The one place that wires skills, tools and hooks around ``llm`` and runs the agent.

    Without skills (``--no-skills``) there is no ``load_skill`` tool, no index and no bodies,
    and the skills directory is not read. With skills, an empty directory is an error:
    silently running without them would spoil an ablation.
    """
    skills = load_skills(skills_dir) if skills_enabled else ()
    if skills_enabled and not skills:
        raise SkillError(f"no skills found in {skills_dir}; use --no-skills to run without")
    hooks = standard_hooks(
        runs_dir,
        tool_call_limit=tool_call_limit,
        load_skill_call_limit=load_skill_call_limit,
        tool_result_max_chars=tool_result_max_chars,
    )
    return run_agent(
        llm=llm,
        registry=build_registry(skills_enabled),
        hooks=hooks,
        root=root,
        skill_index=skill_index(skills),
        skills=skill_bodies(skills),
        run_id=root.resolve().name,
        budget=budget,
    )


def make_gateway(
    settings: Settings, operation_id: str, transport: httpx.BaseTransport | None = None
) -> GatewayLLM:
    return GatewayLLM(
        settings.ai_gateway_url,
        settings.ai_gateway_key.get_secret_value(),
        model=settings.triage_model,
        timeout=settings.request_timeout_s,
        operation_id=operation_id,
        temperature=settings.temperature,
        transport=transport,
    )


def run_with_settings(
    root: Path,
    *,
    llm: LLM,
    settings: Settings,
    skills_enabled: bool,
    max_steps: int,
    runs_dir: Path,
) -> RunResult:
    """``run_triage`` with limits and the skills directory taken from ``settings``."""
    return run_triage(
        root,
        llm=llm,
        skills_dir=settings.skills_dir,
        skills_enabled=skills_enabled,
        runs_dir=runs_dir,
        budget=RunBudget(max_steps, settings.max_blocks),
        tool_call_limit=settings.tool_call_limit,
        load_skill_call_limit=settings.load_skill_call_limit,
        tool_result_max_chars=settings.tool_result_max_chars,
    )
