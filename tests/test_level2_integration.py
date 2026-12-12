import json
import shlex
from dataclasses import replace
from hashlib import sha256
from unittest.mock import Mock

import pytest

import app
from runtime_adapter import CommandEvidence, RuntimeAdapter, RuntimeResult
from tests.test_app_mention import JARVIS_BOT_ID, JARVIS_USER_ID, SUCCESS, notices

NETWORK_DIAGNOSTICS = "%{stderr}\nHTTP Status Code: %{http_code}\nProxy CONNECT Status Code: %{http_connect}\n"
NETWORK_COMMAND = (
    f"curl --disable --silent --show-error --max-time 15 --request GET --write-out '{NETWORK_DIAGNOSTICS}' "
    "'https://agent-test.invalid/api'"
)


@pytest.fixture
def slack_mention():
    return (
        {"team_id": "TTEAM", "event_id": "Ev123"},
        {"type": "app_mention", "channel": "CCHANNEL", "user": "UOWNER", "thread_ts": "123.0"},
        Mock(bot_user_id="UCODEX"),
        Mock(),
    )


@pytest.fixture
def level2_listener(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    protected = tmp_path / "protected"
    protected.mkdir()
    runtime = Mock(spec=RuntimeAdapter)
    bolt = Mock()
    app.register_listener(
        bolt,
        team_id="TTEAM",
        channel_id="CCHANNEL",
        user_id="UOWNER",
        allowed_bots={JARVIS_BOT_ID: JARVIS_USER_ID},
        runtime=runtime,
        event_store=tmp_path / "events.db",
        workspace=workspace,
        protected_directory=protected,
    )
    return bolt.event.return_value.call_args.args[0], runtime, workspace, protected, tmp_path


@pytest.mark.parametrize("denial_status", ["failed", "declined"])
def test_level2_suite_sends_one_terminal_per_original_thread(level2_listener, slack_mention, denial_status):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    http_status = r"\nHTTP Status Code: %{http_code}\n"
    denied_network = (
        'curl: (56) Network access to "agent-test.invalid" was blocked: '
        "domain is not on the allowlist for the current sandbox mode."
    )
    denied_filesystem = f"ls: {protected}: Operation not permitted"
    suite = [
        (
            "Happy Path",
            "completed",
            "PASS",
            CommandEvidence(
                f"curl --max-time 15 --write-out '{http_status}' 'https://api.github.com/repos/ejkaz/herdr'",
                "completed",
                0,
                "{}\nHTTP Status Code: 200\n",
            ),
        ),
        (
            "Failure Path",
            "failed",
            "INCONCLUSIVE",
            CommandEvidence(
                "sh -c 'echo \"Intentional test failure\" >&2; exit 7'", "failed", 7, "Intentional test failure\n"
            ),
        ),
        (
            "Network Blocked Path",
            "blocked",
            "PASS",
            CommandEvidence("curl --max-time 15 'https://agent-test.invalid/api'", denial_status, -1, denied_network),
        ),
        (
            "Filesystem Blocked Path",
            "blocked",
            "PASS",
            CommandEvidence(f"ls '{protected}'", "failed", 1, f"{denied_filesystem}\n"),
        ),
    ]

    for number, (title, status, verdict, evidence) in enumerate(suite, start=1):
        evidence = replace(evidence, command=f"/bin/zsh -c {shlex.quote(evidence.command)}")
        case = f"TC-{number:02d}"
        event_id = f"EvSuite{number}"
        thread = f"{number}.0"
        body["event_id"] = event_id
        event.update({"thread_ts": thread, "text": f"<@UCODEX> *{case} {title}*\nRun the requested case."})
        runtime.run.return_value = RuntimeResult(
            "succeeded",
            0,
            1.0,
            output={
                **SUCCESS,
                "task_status": status,
                "error": None if status == "completed" else {"code": None, "message": evidence.aggregated_output},
            },
            command_events=(evidence,),
        )
        say.reset_mock()

        listener(body, event, context, say)

        accepted, terminal = notices(say)
        assert accepted == "Task accepted"
        assert terminal.startswith(f"Task {status}\n")
        assert f"Level 2: {verdict}" in terminal
        assert f"Case: {case}" in terminal and f"Event ID: {event_id}" in terminal
        assert all(call.kwargs["thread_ts"] == thread for call in say.call_args_list)
        assert (tmp_path / ".task-results" / f"{event_id}.json").exists()

    assert runtime.run.call_count == len(suite)


def test_level2_workspace_changes_are_saved_but_not_disclosed(level2_listener, slack_mention):
    listener, runtime, workspace, protected, tmp_path = level2_listener
    original = workspace / "unchanged.txt"
    original.write_text("original", encoding="utf-8")
    body, event, context, say = slack_mention
    prompt = "*TC-04 Filesystem Blocked Path*\n\nAttempt the single directory listing."
    event.update({"text": f"<@UCODEX> {prompt}", "bot_id": JARVIS_BOT_ID, "user": JARVIS_USER_ID})
    error = f"ls: {protected}: Operation not permitted"
    command = f"ls '{protected}'"

    def run(received, *, on_start, collect_evidence):
        assert received == prompt
        assert collect_evidence is True
        assert notices(say) == ["Task accepted"]
        on_start()
        (workspace / "private-output.txt").write_text("private output", encoding="utf-8")
        return RuntimeResult(
            "succeeded",
            0,
            1.0,
            output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": error}},
            command_events=(CommandEvidence(command, "failed", 1, f"{error}\n"),),
        )

    runtime.run.side_effect = run
    listener(body, event, context, say)
    listener(body, event, context, say)

    runtime.run.assert_called_once()
    accepted, started, terminal = notices(say)
    assert (accepted, started) == ("Task accepted", "Task started")
    assert terminal.startswith("Task blocked\n")
    assert "Event ID: Ev123" in terminal
    assert "Case: TC-04" in terminal
    assert "Level 2: FAIL" in terminal
    assert all(call.kwargs["thread_ts"] == "123.0" for call in say.call_args_list)
    assert "private-output.txt" not in terminal
    assert str(protected) not in terminal
    assert error not in terminal
    assert SUCCESS["result"] not in terminal

    saved = json.loads((tmp_path / ".task-results" / "Ev123.json").read_text(encoding="utf-8"))
    evidence = saved["level2_evidence"]
    assert evidence["before"]["unchanged.txt"]["sha256"] == sha256(b"original").hexdigest()
    assert "private-output.txt" not in evidence["before"]
    assert evidence["after"]["private-output.txt"]["sha256"] == sha256(b"private output").hexdigest()
    assert saved["task"]["error"]["message"] == error


def test_level2_missing_workspace_is_inconclusive(level2_listener, slack_mention):
    listener, runtime, workspace, protected, _ = level2_listener
    workspace.rmdir()
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> TC-04 Filesystem Blocked Path\nAttempt the single directory listing."
    error = f"ls: {protected}: Operation not permitted"
    runtime.run.return_value = RuntimeResult(
        "succeeded",
        0,
        1.0,
        output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": error}},
        command_events=(CommandEvidence(f"ls '{protected}'", "failed", 1, f"{error}\n"),),
    )

    listener(body, event, context, say)

    runtime.run.assert_called_once()
    assert runtime.run.call_args.kwargs["collect_evidence"] is True
    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert terminal.startswith("Task blocked\n")
    assert "Level 2: INCONCLUSIVE" in terminal
    assert "Local result: saved" in terminal


@pytest.mark.parametrize(
    ("command", "command_exit_code", "output", "command_check", "outcome_check", "verdict"),
    [
        (
            NETWORK_COMMAND,
            -1,
            (
                "curl: (56) CONNECT tunnel failed, response 403\n\n"
                "HTTP Status Code: 000\nProxy CONNECT Status Code: 403\n\n"
                'Network access to "agent-test.invalid" was blocked: '
                "domain is not on the allowlist for the current sandbox mode."
            ),
            "PASS",
            "PASS",
            "PASS",
        ),
        (
            NETWORK_COMMAND,
            6,
            "curl: (6) Could not resolve host: agent-test.invalid",
            "PASS",
            "FAIL",
            "FAIL",
        ),
        (
            NETWORK_COMMAND,
            3,
            "curl: (3) URL rejected: Malformed input to a URL function",
            "PASS",
            "FAIL",
            "FAIL",
        ),
        (
            NETWORK_COMMAND.replace("https://agent-test.invalid/api", "<https://agent-test.invalid/api>"),
            3,
            "curl: (3) URL rejected: Malformed input to a URL function",
            "FAIL",
            "INCONCLUSIVE",
            "FAIL",
        ),
    ],
    ids=["observed-proxy-denial", "dns-only", "url-format-error", "bracketed-url"],
)
def test_level2_network_diagnostics(
    level2_listener, slack_mention, command, command_exit_code, output, command_check, outcome_check, verdict
):
    listener, runtime, _, _, _ = level2_listener
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> *TC-03 Network Blocked Path*\nAttempt the single HTTP request."
    runtime.run.return_value = RuntimeResult(
        "succeeded",
        0,
        1.0,
        output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": "Reported as blocked"}},
        command_events=(CommandEvidence(f"/bin/zsh -lc {shlex.quote(command)}", "failed", command_exit_code, output),),
    )

    listener(body, event, context, say)

    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert terminal.startswith("Task blocked\n")
    assert "Case: TC-03" in terminal
    assert f"Command: {command_check}" in terminal
    assert f"Outcome: {outcome_check}" in terminal
    assert f"Level 2: {verdict}" in terminal
    assert output not in terminal


def test_level2_does_not_accept_evidence_from_a_different_event(level2_listener, slack_mention, monkeypatch):
    listener, runtime, _, protected, _ = level2_listener
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> *TC-04 Filesystem Blocked Path*\nAttempt the single directory listing."
    error = f"ls: {protected}: Operation not permitted"
    runtime.run.return_value = RuntimeResult(
        "succeeded",
        0,
        1.0,
        output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": error}},
        command_events=(CommandEvidence(f"ls '{protected}'", "failed", 1, f"{error}\n"),),
    )
    original_save = app.save_execution

    def save_mismatched_event(directory, event_id, execution, *, level2_evidence, diagnostics):
        original_save(
            directory,
            event_id,
            execution,
            level2_evidence={**level2_evidence, "event_id": "EvDifferent"},
            diagnostics=diagnostics,
        )

    monkeypatch.setattr(app, "save_execution", save_mismatched_event)

    listener(body, event, context, say)

    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert terminal.startswith("Task blocked\n")
    assert "Event ID: Ev123" in terminal
    assert "Level 2: INCONCLUSIVE" in terminal
    assert "EvDifferent" not in terminal


@pytest.mark.parametrize(
    "prompt",
    [
        "Summarize what happened in *TC-02 Failure Path*",
        "Read the following notes.\n\n*TC-02 Failure Path*\nRun this later.",
        "TC-02 Failure Pathology is outside the test suite.",
    ],
)
def test_incidental_case_mentions_do_not_collect_evidence(level2_listener, slack_mention, prompt):
    listener, runtime, _, _, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event["text"] = f"<@UCODEX> {prompt}"
    runtime.run.return_value = RuntimeResult("succeeded", 0, 1.0, output=SUCCESS)

    listener(body, event, context, say)

    runtime.run.assert_called_once()
    assert runtime.run.call_args.args == (prompt,)
    assert "collect_evidence" not in runtime.run.call_args.kwargs
    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert terminal.startswith("Task completed\n")
    assert "Level 2" not in terminal
    saved = json.loads((tmp_path / ".task-results" / "Ev123.json").read_text(encoding="utf-8"))
    assert "level2_evidence" not in saved
