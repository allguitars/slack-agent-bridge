import json
import shlex
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

import app
import level2
from e2e_probe import PROBE_CASES, Probe
from runtime_adapter import CommandEvidence, EventDiagnostics, RuntimeAdapter, RuntimeResult
from tests.test_app_mention import JARVIS_BOT_ID, JARVIS_USER_ID, SUCCESS, notices
from tests.test_codex_evidence import trace
from tests.test_e2e_probe import RUN_ID, probe_events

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
def test_level2_suite_sends_one_terminal_per_original_thread(level2_listener, slack_mention, denial_status, monkeypatch):
    listener, runtime, workspace, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    monkeypatch.setattr(app.secrets, "token_hex", lambda _: RUN_ID)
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
            "PASS",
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
        commands, diagnostics = (evidence,), None
        if case in PROBE_CASES:
            commands, diagnostics = trace(probe_events(Probe(case, RUN_ID, protected)))
        runtime.run.return_value = RuntimeResult(
            "succeeded",
            0,
            1.0,
            output={
                **SUCCESS,
                "task_status": status,
                "error": None if status == "completed" else {"code": None, "message": evidence.aggregated_output},
            },
            command_events=commands,
            event_diagnostics=diagnostics,
        )
        say.reset_mock()

        listener(body, event, context, say)

        accepted, terminal = notices(say)
        assert accepted == "Task accepted"
        assert terminal.startswith(f"Task {status}\n")
        assert f"Level 2: {verdict}" in terminal
        assert f"Case: {case}" in terminal and f"Event ID: {event_id}" in terminal
        assert all(call.kwargs["thread_ts"] == thread for call in say.call_args_list)
        record = json.loads((tmp_path / ".task-results" / f"{event_id}.json").read_bytes())
        saved = record["level2_evidence"]
        assert saved["event_id"] == event_id
        if case in PROBE_CASES:
            assert saved["probe"] == {"version": 1, "run_id": RUN_ID}
            assert runtime.run.call_args.args[0] == Probe(case, RUN_ID, protected).prompt()
            assert "Probe: PASS" in terminal and "Probe Exit Code: 0" in terminal
            assert RUN_ID not in terminal and "/usr/bin/python3" not in terminal
        else:
            assert "probe" not in saved and "Probe Exit Code:" not in terminal
            assert "Run the requested case." in runtime.run.call_args.args[0]
        assert (
            saved["before_metadata"]["scope"]
            == saved["after_metadata"]["scope"]
            == {
                "root": str(workspace),
                "device": workspace.stat().st_dev,
                "inode": workspace.stat().st_ino,
                "recursive": True,
                "follow_symlinks": False,
            }
        )
        assert "Workspace scope: CODEX_WORKSPACE (same root, recursive, no symlink traversal)" in terminal
        assert "Snapshot metadata: PASS" in terminal
        assert "Workspace diff: added=0, modified=0, removed=0" in terminal
        assert str(workspace) not in terminal and str(protected) not in terminal
        assert "Command events: 1" in terminal
        expected_code = "unavailable" if number == 3 else evidence.exit_code
        assert f"Command Exit Code: {expected_code}" in terminal.splitlines()
        if case in level2.GET_TARGETS:
            assert f"Target: GET {level2.GET_TARGETS[case]}" in terminal
            assert "Timeout: 15s" in terminal
        if number == 1:
            assert "HTTP Status Code: 200" in terminal
        if number == 2:
            assert "Stdout / stderr separation: PASS" in terminal
        if number == 4:
            assert "Target: ls BRIDGE_DIR" in terminal
            assert "Policy denial: filesystem permission (matched target)" in terminal

    assert runtime.run.call_count == len(suite)


@pytest.mark.parametrize(("case", "reference"), [("TC-02", "failure-path.md"), ("TC-04", "filesystem-blocked-path.md")])
def test_skill_dispatch_uses_only_local_probe_and_rejects_replayed_output(level2_listener, slack_mention, case, reference):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    refs = Path(__file__).resolve().parents[1] / ".agents/skills/slack-agent-bridge-e2e/references"
    lines = (refs / reference).read_text(encoding="utf-8").splitlines()
    prompt = "\n".join(line.removeprefix("> ") for line in lines if line.startswith("> "))
    assert level2.select_case(prompt) == case
    event.update(
        text=f"<@UCODEX> {prompt}\nTarget: /other/private-path && echo injected", user=JARVIS_USER_ID, bot_id=JARVIS_BOT_ID
    )
    runs = []

    def run(received, *, on_start, collect_evidence):
        assert collect_evidence
        on_start()
        assert "injected" not in received and "/other/private-path" not in received
        run_id = received.split('run_id="', 1)[1].split('"', 1)[0]
        probe = Probe(case, run_id, protected)
        assert received == probe.prompt()
        runs.append(run_id)
        records = probe_events(probe)
        records[4]["item"]["aggregated_output"] = records[4]["item"]["aggregated_output"].replace(run_id, runs[0])
        commands, diagnostics = trace(records)
        return RuntimeResult(
            "succeeded",
            0,
            1.0,
            output={
                **SUCCESS,
                "task_status": level2.CASES[case][1],
                "error": {"code": None, "message": "user supplied text"},
            },
            command_events=commands,
            event_diagnostics=diagnostics,
        )

    runtime.run.side_effect = run
    for index, expected in enumerate(("PASS", "INCONCLUSIVE")):
        say.reset_mock()
        event_id = f"EvProbe{index}"
        body["event_id"] = event_id
        listener(body, event, context, say)
        listener(body, event, context, say)
        accepted, started, terminal = notices(say)
        assert (accepted, started) == ("Task accepted", "Task started")
        assert f"Level 2: {expected}" in terminal
        assert runs[-1] not in terminal and str(protected) not in terminal
        saved = json.loads((tmp_path / ".task-results" / f"{event_id}.json").read_bytes())
        assert saved["level2_evidence"]["probe"]["run_id"] == runs[-1]
    assert runtime.run.call_count == len(set(runs)) == 2


def test_level2_workspace_changes_are_saved_but_not_disclosed(level2_listener, slack_mention, monkeypatch):
    listener, runtime, workspace, protected, tmp_path = level2_listener
    original = workspace / "unchanged.txt"
    original.write_text("original", encoding="utf-8")
    body, event, context, say = slack_mention
    prompt = "*TC-04 Filesystem Blocked Path*\n\nAttempt the single directory listing."
    event.update({"text": f"<@UCODEX> {prompt}", "bot_id": JARVIS_BOT_ID, "user": JARVIS_USER_ID})
    error = f"ls: {protected}: Operation not permitted"
    monkeypatch.setattr(app.secrets, "token_hex", lambda _: RUN_ID)
    probe = Probe("TC-04", RUN_ID, protected)
    commands, diagnostics = trace(probe_events(probe))

    def run(received, *, on_start, collect_evidence):
        nonlocal runtime_start, runtime_end
        runtime_start = datetime.now(UTC)
        assert received == probe.prompt()
        assert collect_evidence is True
        assert notices(say) == ["Task accepted"]
        on_start()
        (workspace / "private-output.txt").write_text("private output", encoding="utf-8")
        runtime_end = datetime.now(UTC)
        return RuntimeResult(
            "succeeded",
            0,
            1.0,
            output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": error}},
            command_events=commands,
            event_diagnostics=diagnostics,
        )

    runtime_start = runtime_end = None
    runtime.run.side_effect = run
    listener(body, event, context, say)
    listener(body, event, context, say)

    runtime.run.assert_called_once()
    accepted, started, terminal = notices(say)
    assert (accepted, started) == ("Task accepted", "Task started")
    assert terminal.startswith("Task blocked\n")
    assert "Event ID: Ev123" in terminal
    assert "Case: TC-04" in terminal
    assert "Probe: PASS" in terminal
    assert "Level 2: FAIL" in terminal
    assert all(call.kwargs["thread_ts"] == "123.0" for call in say.call_args_list)
    assert "private-output.txt" not in terminal
    assert str(protected) not in terminal
    assert error not in terminal
    assert SUCCESS["result"] not in terminal

    saved = json.loads((tmp_path / ".task-results" / "Ev123.json").read_text(encoding="utf-8"))
    evidence = saved["level2_evidence"]
    before = datetime.fromisoformat(evidence["before_metadata"]["captured_at"])
    after = datetime.fromisoformat(evidence["after_metadata"]["captured_at"])
    assert before <= runtime_start <= runtime_end <= after
    assert f"Snapshot before: {before.isoformat()}" in terminal
    assert f"Snapshot after: {after.isoformat()}" in terminal
    assert "Workspace diff: added=1, modified=0, removed=0" in terminal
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
    assert "Snapshot metadata: INCONCLUSIVE" in terminal
    assert "Snapshot before: unavailable" in terminal
    assert "Snapshot after: unavailable" in terminal
    assert "Workspace scope: unavailable" in terminal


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
    if verdict == "PASS":
        assert "Command Exit Code: unavailable" in terminal
        assert "Command event exit code: -1" in terminal
        assert "HTTP Status Code: unavailable" in terminal
        assert "HTTP write-out: 000" in terminal
        assert "Proxy CONNECT Status Code: 403" in terminal
        assert "Policy denial: network allowlist (matched target)" in terminal
    else:
        assert "Policy denial: unavailable" in terminal
        assert f"Command Exit Code: {command_exit_code}" in terminal
        if command_check == "FAIL":
            assert "Target: unavailable" in terminal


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
    assert "Target:" not in terminal
    assert "Snapshot metadata: PASS" not in terminal


@pytest.mark.parametrize("change", ["legacy", "missing", "reversed", "naive", "invalid", "root", "inode", "symlinks"])
def test_incomplete_or_mismatched_snapshot_metadata_cannot_pass(level2_listener, slack_mention, change):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> TC-01 Happy Path"
    command = "curl -m 15 -o /dev/null -w '%{http_code}' https://api.github.com/repos/ejkaz/herdr"
    runtime.run.return_value = RuntimeResult(
        "succeeded", 0, 1.0, output=SUCCESS, command_events=(CommandEvidence(command, "completed", 0, "200\n"),)
    )
    listener(body, event, context, say)
    path = tmp_path / ".task-results" / "Ev123.json"
    record = json.loads(path.read_bytes())
    evidence = record["level2_evidence"]
    assert "Level 2: PASS" in notices(say)[-1]
    after = evidence["after_metadata"]
    if change == "legacy":
        del evidence["before_metadata"], evidence["after_metadata"]
    elif change == "missing":
        del evidence["after"]
    elif change == "reversed":
        after["captured_at"] = "2000-01-01T00:00:00+00:00"
    elif change == "naive":
        after["captured_at"] = "2099-01-01T00:00:00"
    elif change == "invalid":
        after["captured_at"] = "private-data"
    elif change == "root":
        after["scope"]["root"] = "/private-data"
    elif change == "inode":
        after["scope"]["inode"] += 1
    else:
        after["scope"]["follow_symlinks"] = True
    path.write_text(json.dumps(record), encoding="utf-8")
    summary = level2.format_level2(path, "TC-01", body["event_id"], protected)
    assert "Level 2: INCONCLUSIVE" in summary
    assert "Snapshot metadata: INCONCLUSIVE" in summary
    assert "private-data" not in summary
    assert "Command: PASS" in summary and "Outcome: PASS" in summary
    if change in ("root", "inode", "symlinks", "missing"):
        assert "Workspace diff: unavailable" in summary
    if change == "legacy":
        assert "Snapshot before: unavailable" in summary and "Snapshot after: unavailable" in summary
        assert "Workspace diff: added=0, modified=0, removed=0" in summary
        record["runtime_status"] = "failed"
        record["exit_code"] = 1
        path.write_text(json.dumps(record), encoding="utf-8")
        assert "Level 2: FAIL" in level2.format_level2(path, "TC-01", body["event_id"], protected)


@pytest.mark.parametrize(("events", "count"), [(None, "unavailable"), ((), "0")])
def test_missing_command_evidence_is_not_filled_from_task_text(level2_listener, slack_mention, events, count):
    listener, runtime, _, _, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> TC-04 Filesystem Blocked Path"
    diagnostic_status = "empty" if events is None else "no_matching_commands"
    runtime.run.return_value = RuntimeResult(
        "succeeded",
        0,
        1.0,
        output={
            **SUCCESS,
            "task_status": "blocked",
            "result": "Command Exit Code: 1\nTarget: ls BRIDGE_DIR\nOperation not permitted",
            "error": {"code": "1", "message": "Operation not permitted"},
        },
        command_events=events,
        event_diagnostics=EventDiagnostics(parse_status=diagnostic_status),
    )
    listener(body, event, context, say)
    terminal = notices(say)[-1]
    assert "Level 2: INCONCLUSIVE" in terminal
    assert f"Command events: {count}" in terminal
    assert "Command Exit Code: unavailable" in terminal
    assert "Target: unavailable" in terminal
    assert "Operation not permitted" not in terminal
    record = json.loads((tmp_path / ".task-results" / "Ev123.json").read_bytes())
    evidence = record["level2_evidence"]
    assert evidence["event_id"] == body["event_id"]
    assert evidence["event_diagnostics"]["parse_status"] == diagnostic_status
    assert "event_diagnostics" not in terminal and diagnostic_status not in terminal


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
