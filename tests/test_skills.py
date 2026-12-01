import re
from pathlib import Path

import pytest
from helpers import SKILL_BODY, VERDICT_ARGS, call, invoke, reply

from triage.agent import run_agent
from triage.enums import Category, ErrorCode, StopReason
from triage.hooks import HookRegistry
from triage.llm import ScriptedLLM
from triage.models import (
    LOW_CONFIDENCE_MAX,
    RunBudget,
    RunResult,
    ToolContext,
)
from triage.prompt import build_system_prompt
from triage.skills import (
    MAX_BODY_LINES,
    MAX_DESCRIPTION_CHARS,
    SkillError,
    load_skills,
    skill_bodies,
    skill_index,
)
from triage.tools import build_registry

REAL_SKILLS = Path(__file__).resolve().parent.parent / "skills"


def _write(
    directory: Path, name: str, description: str = "How to do it", body: str = "text"
) -> Path:
    path = directory / f"{name}.md"
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n{body}\n")
    return path


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "skills"
    directory.mkdir()
    _write(directory, "alpha", "Alpha description", f"# Alpha\n{SKILL_BODY}")
    _write(directory, "beta", "Beta description", "# Beta\nsteps")
    return directory


def _run(skills_enabled: bool, skills_dir: Path, root: Path, llm: ScriptedLLM) -> RunResult:
    skills = load_skills(skills_dir) if skills_enabled else ()
    return run_agent(
        llm=llm,
        registry=build_registry(skills_enabled),
        hooks=HookRegistry(),
        root=root,
        skill_index=skill_index(skills),
        skills=skill_bodies(skills),
        run_id="run-1",
        budget=RunBudget(max_steps=6, max_blocks=3),
    )


def test_index_has_names_and_descriptions_but_no_body(skills_dir: Path) -> None:
    index = skill_index(load_skills(skills_dir))
    assert "alpha" in index
    assert "Alpha description" in index
    assert "beta: Beta description" in index
    assert SKILL_BODY not in index


def test_index_is_empty_without_skills() -> None:
    assert skill_index(()) == ""


def test_loader_returns_body_without_frontmatter(skills_dir: Path) -> None:
    alpha = load_skills(skills_dir)[0]
    assert alpha.body == f"# Alpha\n{SKILL_BODY}"
    assert "description:" not in alpha.body
    assert "---" not in alpha.body


def test_skills_are_sorted_and_immutable(skills_dir: Path) -> None:
    skills = load_skills(skills_dir)
    assert [skill.name for skill in skills] == ["alpha", "beta"]
    with pytest.raises(AttributeError):
        skills[0].body = "changed"  # type: ignore[misc]
    with pytest.raises(TypeError):
        skill_bodies(skills)["alpha"] = "changed"  # type: ignore[index]


def test_name_must_match_file_name(skills_dir: Path) -> None:
    (skills_dir / "gamma.md").write_text("---\nname: other\ndescription: d\n---\nbody\n")
    with pytest.raises(SkillError, match=r"gamma\.md.*'other'"):
        load_skills(skills_dir)


def _fm(*lines: str) -> bytes:
    return ("---\n" + "\n".join(lines) + "\n---\nbody\n").encode()


_ALIAS_BOMB = _fm(
    "a0: &a0 [x, x, x, x, x, x, x, x, x, x]",
    *(
        f"a{index}: &a{index} [" + ", ".join([f"*a{index - 1}"] * 10) + "]"
        for index in range(1, 10)
    ),
    "name: *a9",
    "description: d",
)


@pytest.mark.parametrize(
    ("content", "reason"),
    [
        (b"no frontmatter\n", "missing frontmatter"),
        (b"---\nname: gamma\ndescription: d\nbody never closed\n", "not closed"),
        (_fm("name: [unclosed"), "not valid YAML"),
        (_fm("- just", "- a list"), "frontmatter: Input should be a valid dictionary"),
        (_fm("name: gamma"), "description: Field required"),
        (_fm("name: gamma", "description: d", "extra: x"), "extra: Extra inputs"),
        (
            _fm("name: gamma", f"description: {'x' * (MAX_DESCRIPTION_CHARS + 1)}"),
            "description: String should have at most 120",
        ),
        (_fm("name: gamma", 'description: "two\\nlines"'), "description must be one line"),
        (_fm("name: gamma", "description: ''"), "description: String should have at least 1"),
        (_fm("name: gamma", "name: other", "description: d"), "duplicate key"),
        (_fm("name: gamma", "description: !!python/object/apply:os.getcwd []"), "not valid YAML"),
        (b"---\nname: gamma\ndescription: \xff\xfe\n---\nbody\n", "codec can't decode"),
        (_ALIAS_BOMB, "name: Input should be a valid string"),
        (_fm("name: gamma", "description: d", "pad: " + "x" * 2000), "longer than 2000"),
    ],
)
def test_bad_frontmatter_fails_at_load(skills_dir: Path, content: bytes, reason: str) -> None:
    (skills_dir / "gamma.md").write_bytes(content)
    with pytest.raises(SkillError, match=rf"^gamma\.md: .*{reason}") as caught:
        load_skills(skills_dir)
    assert len(str(caught.value)) < 600  # short 'loc: msg' list, never the echoed input


def test_utf8_bom_is_accepted(skills_dir: Path) -> None:
    (skills_dir / "gamma.md").write_bytes(b"\xef\xbb\xbf" + _fm("name: gamma", "description: d"))
    assert load_skills(skills_dir)[-1].name == "gamma"


def test_directory_named_like_a_skill_fails_with_skill_error(skills_dir: Path) -> None:
    (skills_dir / "d.md").mkdir()
    with pytest.raises(SkillError, match=r"^d\.md: "):
        load_skills(skills_dir)


def test_skills_quote_real_categories_and_leave_confidence_to_the_prompt() -> None:
    text = "\n".join(skill.body for skill in load_skills(REAL_SKILLS))
    categoryish = set(re.findall(r"`(\w+_(?:bug|issue))`", text))
    assert categoryish
    assert categoryish <= {category.value for category in Category}
    assert not re.search(r"confidence\s*(<=|>=|means)", text)
    assert str(LOW_CONFIDENCE_MAX) in build_system_prompt("")


def test_skill_bodies_mention_no_registered_tool_name() -> None:
    text = "\n".join(skill.body for skill in load_skills(REAL_SKILLS))
    for name in build_registry().names():
        assert not re.search(rf"\b{name}\b", text), name


def test_body_over_limit_fails_and_limit_itself_passes(skills_dir: Path) -> None:
    _write(skills_dir, "gamma", body="\n".join(["line"] * MAX_BODY_LINES))
    assert load_skills(skills_dir)[-1].name == "gamma"
    _write(skills_dir, "gamma", body="\n".join(["line"] * (MAX_BODY_LINES + 1)))
    with pytest.raises(SkillError, match="longer than"):
        load_skills(skills_dir)


def test_missing_directory_fails(tmp_path: Path) -> None:
    with pytest.raises(SkillError, match="not found"):
        load_skills(tmp_path / "nope")


def test_real_skills_directory_loads() -> None:
    skills = load_skills(REAL_SKILLS)
    assert [skill.name for skill in skills] == ["env-signals", "flaky-analysis", "timeout-triage"]
    assert all(skill.body.startswith("# ") for skill in skills)


def test_load_skill_returns_body(skills_dir: Path, root: Path) -> None:
    ctx = ToolContext(root=root, run_id="r", skills=skill_bodies(load_skills(skills_dir)))
    load = build_registry().get("load_skill")
    assert load is not None
    assert invoke(load, {"name": "alpha"}, ctx) == f"# Alpha\n{SKILL_BODY}"


def test_unknown_skill_lists_available_names(skills_dir: Path, root: Path) -> None:
    llm = ScriptedLLM(
        [reply(call("load_skill", {"name": "zzz"})), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    result = _run(True, skills_dir, root, llm)
    seen = next(
        message["content"] for message in llm.calls[-1].messages if message["role"] == "tool"
    )
    assert seen.startswith(f"ERROR[{ErrorCode.TOOL_FAILED}]")
    assert "unknown skill 'zzz'; available: alpha, beta" in seen
    assert result.stop_reason is StopReason.FINAL


def test_disabled_skills_remove_tool_and_index(skills_dir: Path, root: Path) -> None:
    assert "load_skill" not in build_registry(False).names()
    assert "load_skill" in build_registry(True).names()
    llm = ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])
    _run(False, skills_dir, root, llm)
    first = llm.calls[0]
    assert "Skills" not in first.system
    assert "alpha" not in first.system
    assert "load_skill" not in {schema["name"] for schema in first.tools}


def test_enabled_skills_prompt_has_index_and_body_only_after_load(
    skills_dir: Path, root: Path
) -> None:
    llm = ScriptedLLM(
        [reply(call("load_skill", {"name": "alpha"})), reply(call("submit_verdict", VERDICT_ARGS))]
    )
    _run(True, skills_dir, root, llm)
    first, second = llm.calls
    assert "alpha: Alpha description" in first.system
    assert SKILL_BODY not in first.system
    assert SKILL_BODY not in str(first.messages)
    assert "load_skill" in {schema["name"] for schema in first.tools}
    assert SKILL_BODY not in second.system
    assert SKILL_BODY in str(second.messages)
