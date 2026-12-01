"""Skills: markdown checklists the model loads on demand (progressive disclosure).

Skills are validated when loaded, so a broken file fails at startup, not mid-run.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

FRONTMATTER_DELIMITER = "---"
MAX_DESCRIPTION_CHARS = 120
MAX_BODY_LINES = 40
MAX_FRONTMATTER_CHARS = 2000


class SkillError(Exception):
    """A skill file is missing, malformed or breaks the skill rules."""


class SkillFrontmatter(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    name: str = Field(min_length=1)
    description: str = Field(min_length=1, max_length=MAX_DESCRIPTION_CHARS)

    @field_validator("description")
    @classmethod
    def _one_line(cls, value: str) -> str:
        if "\n" in value or "\r" in value:
            raise ValueError("description must be one line")
        return value


@dataclass(frozen=True)
class Skill:
    name: str
    description: str
    body: str


def _split(text: str) -> tuple[str, str]:
    lines = text.splitlines()
    if not lines or lines[0].strip() != FRONTMATTER_DELIMITER:
        raise SkillError("missing frontmatter (file must start with '---')")
    for end, line in enumerate(lines[1:], start=1):
        if line.strip() == FRONTMATTER_DELIMITER:
            return "\n".join(lines[1:end]), "\n".join(lines[end + 1 :]).strip()
    raise SkillError("frontmatter is not closed with '---'")


class _StrictLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        keys = [self.construct_object(key, deep=True) for key, _ in node.value]
        duplicates = {key for key in keys if keys.count(key) > 1}
        if duplicates:
            raise yaml.constructor.ConstructorError(
                None, None, f"duplicate key {sorted(map(str, duplicates))}", node.start_mark
            )
        return super().construct_mapping(node, deep)


def _read_frontmatter(path: Path) -> tuple[SkillFrontmatter, str]:
    raw_meta, body = _split(path.read_text(encoding="utf-8-sig"))
    if len(raw_meta) > MAX_FRONTMATTER_CHARS:
        raise SkillError(f"frontmatter is longer than {MAX_FRONTMATTER_CHARS} characters")
    try:
        data = yaml.load(raw_meta, Loader=_StrictLoader)
        return SkillFrontmatter.model_validate(data), body
    except yaml.YAMLError as exc:
        raise SkillError(f"frontmatter is not valid YAML: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(
            f"{'.'.join(map(str, error['loc'])) or 'frontmatter'}: {error['msg']}"
            for error in exc.errors(include_input=False)
        )
        raise SkillError(f"invalid frontmatter: {problems}") from exc


def _parse(path: Path) -> Skill:
    try:
        meta, body = _read_frontmatter(path)
        if meta.name != path.stem:
            raise SkillError(f"name '{meta.name}' does not match file name '{path.stem}'")
        if len(body.splitlines()) > MAX_BODY_LINES:
            raise SkillError(f"body is longer than {MAX_BODY_LINES} lines")
    except (SkillError, OSError, UnicodeDecodeError) as exc:
        raise SkillError(f"{path.name}: {exc}") from exc
    return Skill(meta.name, meta.description, body)


def load_skills(directory: Path) -> tuple[Skill, ...]:
    """Load every ``*.md`` in ``directory``, sorted by name; any invalid file raises."""
    if not directory.is_dir():
        raise SkillError(f"skills directory not found: {directory}")
    return tuple(_parse(path) for path in sorted(directory.glob("*.md")))


def skill_index(skills: tuple[Skill, ...]) -> str:
    """Name and one-line description per skill, never bodies; empty without skills."""
    return "\n".join(f"- {skill.name}: {skill.description}" for skill in skills)


def skill_bodies(skills: tuple[Skill, ...]) -> Mapping[str, str]:
    """Read-only name -> body map for ``ToolContext.skills``."""
    return MappingProxyType({skill.name: skill.body for skill in skills})
