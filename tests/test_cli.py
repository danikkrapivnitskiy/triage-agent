import json
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

import httpx
import pytest
from helpers import VERDICT_ARGS, call, reply

from triage import cli, factory
from triage.config import Settings
from triage.enums import STOP_REASON_EXIT_CODE, ExitCode, StopReason
from triage.llm import ScriptedLLM
from triage.models import LLMResponse, RunBudget, RunResult
from triage.skills import SkillError

GATEWAY_KEY = "plainkey-ABCDEF0123456789"  # matches no redaction pattern on purpose
SKILL = "---\nname: demo\ndescription: demo skill\n---\nUNIQUE-BODY-91c2\n"


@pytest.fixture
def skills_dir(tmp_path: Path) -> Path:
    path = tmp_path / "skills"
    path.mkdir()
    (path / "demo.md").write_text(SKILL)
    return path


def triage(
    root: Path, llm: ScriptedLLM, skills_dir: Path, tmp_path: Path, skills: bool = True
) -> RunResult:
    return factory.run_triage(
        root,
        llm=llm,
        skills_dir=skills_dir,
        skills_enabled=skills,
        runs_dir=tmp_path / "runs",
        budget=RunBudget(3, 3),
        tool_call_limit=3,
        load_skill_call_limit=2,
        tool_result_max_chars=4000,
    )


def verdict() -> ScriptedLLM:
    return ScriptedLLM([reply(call("submit_verdict", VERDICT_ARGS))])


def test_exit_code_mapping_is_explicit_per_stop_reason() -> None:
    assert STOP_REASON_EXIT_CODE == {
        StopReason.FINAL: ExitCode.OK,
        StopReason.ERROR: ExitCode.ERROR,
        StopReason.MAX_STEPS: ExitCode.INCOMPLETE,
        StopReason.NO_VERDICT: ExitCode.INCOMPLETE,
        StopReason.BLOCKED: ExitCode.BLOCKED,
    }
    assert [int(code) for code in ExitCode] == [0, 1, 2, 3]


@pytest.mark.parametrize(
    ("responses", "root_ok", "stop", "code"),
    [
        ([reply(call("submit_verdict", VERDICT_ARGS))], True, StopReason.FINAL, 0),
        ([reply(call("list_failures"))] * 3, True, StopReason.MAX_STEPS, 2),
        ([reply(text="hm")] * 3, True, StopReason.NO_VERDICT, 2),
        (
            [reply(call("read_log", {"test_id": "../../x"}, id=str(index))) for index in range(3)],
            True,
            StopReason.BLOCKED,
            3,
        ),
        ([reply()], False, StopReason.ERROR, 1),
    ],
)
def test_run_exit_code_follows_the_stop_reason(
    responses: list[LLMResponse],
    root_ok: bool,
    stop: StopReason,
    code: int,
    root: Path,
    skills_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    target = root if root_ok else tmp_path / "missing"
    result = triage(target, ScriptedLLM(responses), skills_dir, tmp_path)
    assert result.stop_reason is stop
    assert cli.report(result, tmp_path / "runs") == code
    assert f"stop_reason: {stop}" in capsys.readouterr().out


def test_with_skills_the_model_sees_index_and_load_skill(
    root: Path, skills_dir: Path, tmp_path: Path
) -> None:
    llm = verdict()
    triage(root, llm, skills_dir, tmp_path)
    assert "demo: demo skill" in llm.calls[0].system
    assert "UNIQUE-BODY-91c2" not in llm.calls[0].system
    assert "load_skill" in [schema["name"] for schema in llm.calls[0].tools]


def test_no_skills_means_no_tool_no_index_no_bodies(
    root: Path, skills_dir: Path, tmp_path: Path
) -> None:
    llm = ScriptedLLM([reply(call("load_skill", {"name": "demo"})), reply()])
    result = triage(root, llm, skills_dir, tmp_path, skills=False)
    first = llm.calls[0]
    assert "load_skill" not in [schema["name"] for schema in first.tools]
    assert "demo" not in first.system
    assert "Skills" not in first.system
    assert "UNIQUE-BODY-91c2" not in str(llm.calls[1].messages)
    assert "ERROR[unknown_tool]" in str(llm.calls[1].messages)
    assert result.stop_reason is not StopReason.FINAL


def test_no_skills_does_not_read_the_skills_dir(root: Path, tmp_path: Path) -> None:
    assert triage(root, verdict(), tmp_path / "absent", tmp_path, skills=False).verdict


def test_empty_skills_dir_is_an_error_with_skills_enabled(root: Path, tmp_path: Path) -> None:
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(SkillError, match="--no-skills"):
        triage(root, verdict(), empty, tmp_path)


def test_fixture_root_is_left_untouched(root: Path, skills_dir: Path, tmp_path: Path) -> None:
    fixture = [root / "junit.xml", root / "logs", root / "tests"]

    def snapshot() -> list[Path]:
        return sorted(path for top in fixture for path in [top, *top.rglob("*")])

    before = snapshot()
    triage(root, verdict(), skills_dir, tmp_path)
    assert snapshot() == before
    assert list((tmp_path / "runs").glob("*.json"))


def test_summary_has_verdict_steps_and_tokens(root: Path, skills_dir: Path, tmp_path: Path) -> None:
    text = cli.summarize(triage(root, verdict(), skills_dir, tmp_path))
    assert "verdict: flaky (confidence 0.7)" in text
    assert "steps: 1, tokens: 10 in / 2 out" in text


def test_summary_of_an_error_run_shows_the_reason(tmp_path: Path, skills_dir: Path) -> None:
    result = triage(tmp_path / "missing", verdict(), skills_dir, tmp_path)
    assert "is missing: junit.xml" in cli.summarize(result)


def test_parse_args_defaults_and_flags() -> None:
    args = cli.parse_args(["run", "dir", "--max-steps", "4", "--no-skills"])
    assert (args.fixture_dir, args.max_steps, args.no_skills) == (Path("dir"), 4, True)
    assert cli.parse_args(["run", "dir"]).max_steps is None


def test_invalid_settings_show_one_value_free_line(capsys: pytest.CaptureFixture[str]) -> None:
    def bad_url() -> Settings:
        return Settings(_env_file=None, AI_GATEWAY_URL="gw.invalid", AI_GATEWAY_KEY="k-123456")

    assert cli.main(["run", "somewhere"], load_settings=bad_url) == ExitCode.ERROR
    err = capsys.readouterr().err
    assert "AI_GATEWAY_URL" in err
    assert "k-123456" not in err
    assert len(err.strip().splitlines()) == 1


@pytest.mark.parametrize("argv", [[], ["run"], ["run", "d", "--max-steps", "x"], ["nope"]])
def test_usage_errors_exit_with_error_code_1(
    argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as info:
        cli.parse_args(argv)
    assert info.value.code == int(ExitCode.ERROR)
    assert "usage:" in capsys.readouterr().err


def test_help_still_exits_0() -> None:
    with pytest.raises(SystemExit) as info:
        cli.parse_args(["--help"])
    assert info.value.code == 0


def test_missing_settings_give_one_line_exit_1_without_values(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("AI_GATEWAY_KEY", "   ")  # blank: must not be echoed back
    monkeypatch.delenv("AI_GATEWAY_URL", raising=False)
    assert (
        cli.main(["run", "somewhere"], load_settings=lambda: Settings(_env_file=None))
        == ExitCode.ERROR
    )
    err = capsys.readouterr().err
    assert len(err.strip().splitlines()) == 1
    assert "AI_GATEWAY_URL" in err
    assert "Traceback" not in err


class ClosingTransport(httpx.MockTransport):
    """A MockTransport that notes when the client owning it was closed."""

    closed = False

    def close(self) -> None:
        self.closed = True
        super().close()


class Gateway:
    """The real ``GatewayLLM`` built by ``factory.make_gateway`` on a mock transport."""

    def __init__(self, settings: Settings, *bodies: dict[str, Any], status: int = 200) -> None:
        self.settings = settings
        self.bodies = list(bodies)
        self.status = status
        self.requests: list[dict[str, Any]] = []
        self.headers: list[httpx.Headers] = []
        self.timeouts: list[dict[str, float]] = []
        self.transport = ClosingTransport(self.handler)

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        self.headers.append(request.headers)
        self.timeouts.append(request.extensions["timeout"])
        body = self.bodies[min(len(self.requests), len(self.bodies)) - 1]
        return httpx.Response(self.status, json=body)

    def main(self, *argv: str) -> int:
        return cli.main(
            list(argv),
            load_settings=lambda: self.settings,
            make_gateway=partial(factory.make_gateway, transport=self.transport),
        )


def chat(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    call = {"id": "c1", "function": {"name": name, "arguments": json.dumps(arguments)}}
    return {
        "choices": [{"finish_reason": "tool_calls", "message": {"tool_calls": [call]}}],
        "usage": {"prompt_tokens": 5, "completion_tokens": 1},
    }


@pytest.fixture
def wired(tmp_path: Path, skills_dir: Path) -> Callable[..., Gateway]:
    def install(*bodies: dict[str, Any], status: int = 200, skills: Path | None = None) -> Gateway:
        settings = Settings(
            _env_file=None,
            AI_GATEWAY_URL="https://gw.invalid",
            AI_GATEWAY_KEY=GATEWAY_KEY,
            TRIAGE_MODEL="prov/agent",
            request_timeout_s=7.5,
            skills_dir=skills or skills_dir,
            runs_dir=tmp_path / "runs",
        )
        return Gateway(settings, *bodies, status=status)

    return install


def test_main_happy_path_wires_settings_into_the_gateway(
    wired: Callable[..., Gateway],
    root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway = wired(chat("submit_verdict", VERDICT_ARGS))
    assert gateway.main("run", str(root)) == ExitCode.OK
    assert gateway.requests[0]["model"] == "prov/agent"
    assert gateway.headers[0]["x-operation-id"] == cli.OPERATION_ID
    assert gateway.timeouts[0]["read"] == 7.5
    assert gateway.transport.closed
    out = capsys.readouterr().out
    assert "verdict: flaky" in out
    assert GATEWAY_KEY not in out
    assert len(list((tmp_path / "runs").glob("*.json"))) == 1


def test_main_passes_max_steps_to_the_budget(wired: Callable[..., Gateway], root: Path) -> None:
    gateway = wired(chat("list_failures", {}))
    assert gateway.main("run", str(root), "--max-steps", "2") == ExitCode.INCOMPLETE
    assert len(gateway.requests) == 2


def test_main_without_max_steps_uses_the_settings_default(
    wired: Callable[..., Gateway], root: Path
) -> None:
    gateway = wired(chat("list_failures", {}))
    gateway.main("run", str(root))
    assert len(gateway.requests) == Settings.model_fields["max_steps"].default


def test_main_rejects_zero_max_steps_without_calling_the_gateway(
    wired: Callable[..., Gateway], root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = wired(chat("list_failures", {}))
    assert gateway.main("run", str(root), "--max-steps", "0") == ExitCode.ERROR
    assert gateway.requests == []
    assert "--max-steps" in capsys.readouterr().err


def test_main_skill_error_exits_1_and_closes_the_client(
    wired: Callable[..., Gateway], root: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    empty = tmp_path / "no-skills-here"
    empty.mkdir()
    gateway = wired(chat("list_failures", {}), skills=empty)
    assert gateway.main("run", str(root)) == ExitCode.ERROR
    assert "--no-skills" in capsys.readouterr().err
    assert gateway.requests == []
    assert gateway.transport.closed


def test_main_no_skills_flag_reaches_the_prompt(wired: Callable[..., Gateway], root: Path) -> None:
    gateway = wired(chat("submit_verdict", VERDICT_ARGS))
    assert gateway.main("run", str(root), "--no-skills") == ExitCode.OK
    sent = gateway.requests[0]
    assert "load_skill" not in [schema["function"]["name"] for schema in sent["tools"]]
    assert "demo skill" not in sent["messages"][0]["content"]


def test_key_echoed_by_the_gateway_never_reaches_output_or_transcript(
    wired: Callable[..., Gateway],
    root: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    echo = {"error": f"invalid api key {GATEWAY_KEY} for request"}
    gateway = wired(echo, status=401)
    assert gateway.main("run", str(root)) == ExitCode.ERROR
    captured = capsys.readouterr()
    transcripts = list((tmp_path / "runs").glob("*.json"))
    assert len(gateway.requests) == 1
    assert "HTTP 401" in captured.out
    assert len(transcripts) == 1
    for text in (captured.out, captured.err, transcripts[0].read_text()):
        assert GATEWAY_KEY not in text
