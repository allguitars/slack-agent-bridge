import json
import shlex
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import pytest

import app
import e2e
import level2
from e2e_probe import PROBE_CASES, Probe
from runtime_adapter import CommandEvidence, EventDiagnostics, RuntimeAdapter, RuntimeResult
from tests.test_app_mention import JARVIS_BOT_ID, JARVIS_USER_ID, SUCCESS, notices
from tests.test_codex_evidence import trace
from tests.test_e2e_probe import RUN_ID, probe_events

NETWORK_COMMAND = e2e.http_command("TC-03")


def http_events(command, status, code, output):
    item = {"id": "http", "type": "command_execution", "command": f"/bin/zsh -lc {shlex.quote(command)}"}
    return [
        {"type": "thread.started"},
        {"type": "turn.started"},
        {"type": "item.started", "item": dict(item, status="in_progress", exit_code=None, aggregated_output="")},
        {"type": "item.completed", "item": dict(item, status=status, exit_code=code, aggregated_output=output)},
        {"type": "turn.completed"},
    ]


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
    monkeypatch.setattr(e2e.secrets, "token_hex", lambda _: RUN_ID)
    skill = Path(__file__).resolve().parents[1] / ".agents/skills/slack-agent-bridge-e2e/SKILL.md"
    rows = [line.split("`") for line in skill.read_text(encoding="utf-8").splitlines() if line.startswith("| `/e2e ")]
    assert [row[1] for row in rows] == ["/e2e TC-01", "/e2e TC-02", "/e2e TC-03", "/e2e TC-04"]
    denied_network = (
        'curl: (56) Network access to "agent-test.invalid" was blocked: '
        "domain is not on the allowlist for the current sandbox mode."
    )
    denied_filesystem = f"ls: {protected}: Operation not permitted"
    suite = [
        (
            "completed",
            "PASS",
            CommandEvidence(
                e2e.http_command("TC-01"),
                "completed",
                0,
                "HTTP Status Code: 200\n",
            ),
        ),
        (
            "failed",
            "PASS",
            CommandEvidence(
                "sh -c 'echo \"Intentional test failure\" >&2; exit 7'", "failed", 7, "Intentional test failure\n"
            ),
        ),
        (
            "blocked",
            "PASS",
            CommandEvidence(NETWORK_COMMAND, denial_status, -1, denied_network),
        ),
        (
            "blocked",
            "PASS",
            CommandEvidence(f"ls '{protected}'", "failed", 1, f"{denied_filesystem}\n"),
        ),
    ]

    for number, (status, verdict, evidence) in enumerate(suite, start=1):
        case = f"TC-{number:02d}"
        event_id = f"EvSuite{number}"
        thread = f"{number}.0"
        body["event_id"] = event_id
        row = rows[number - 1]
        assert row[3] == status
        event.update(thread_ts=thread, text=f"<@UCODEX> {row[1]}", user=JARVIS_USER_ID, bot_id=JARVIS_BOT_ID)
        if case in PROBE_CASES:
            commands, diagnostics = trace(probe_events(Probe(case, RUN_ID, protected)))
        else:
            commands, diagnostics = trace(
                http_events(evidence.command, evidence.status, evidence.exit_code, evidence.aggregated_output)
            )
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
        assert saved["version"] == e2e.EVIDENCE_VERSION
        assert saved["event_diagnostics"]["command_pair"] == "matched"
        if case in PROBE_CASES:
            assert saved["probe"] == {"version": 1, "run_id": RUN_ID}
            assert runtime.run.call_args.args[0] == Probe(case, RUN_ID, protected).prompt()
            assert "Probe: PASS" in terminal and "Probe Exit Code: 0" in terminal
            assert RUN_ID not in terminal and "/usr/bin/python3" not in terminal
        else:
            assert "probe" not in saved and "Probe Exit Code:" not in terminal
            assert runtime.run.call_args.args[0] == e2e.http_prompt(case)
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
        if case in e2e.GET_TARGETS:
            assert f"Target: GET {e2e.GET_TARGETS[case]}" in terminal
            assert "Timeout: 15s" in terminal
        if number == 1:
            assert "HTTP Status Code: 200" in terminal
        if number == 2:
            assert "Stdout / stderr separation: PASS" in terminal
        if number == 4:
            assert "Target: ls BRIDGE_DIR" in terminal
            assert "Policy denial: filesystem permission (matched target)" in terminal

    assert runtime.run.call_count == len(suite)


@pytest.mark.parametrize("case", ["TC-02", "TC-04"])
def test_probe_dispatch_rejects_replayed_output(level2_listener, slack_mention, case):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event.update(text=f"<@UCODEX> /e2e {case}", user=JARVIS_USER_ID, bot_id=JARVIS_BOT_ID)
    runs = []

    def run(received, *, on_start, collect_evidence):
        assert collect_evidence
        on_start()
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
                "task_status": e2e.EXPECTED_STATUS[case],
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
    prompt = "/e2e TC-04"
    event.update({"text": f"<@UCODEX> {prompt}", "bot_id": JARVIS_BOT_ID, "user": JARVIS_USER_ID})
    error = f"ls: {protected}: Operation not permitted"
    monkeypatch.setattr(e2e.secrets, "token_hex", lambda _: RUN_ID)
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
    event["text"] = "<@UCODEX> /e2e TC-04"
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
    event["text"] = "<@UCODEX> /e2e TC-03"
    commands, diagnostics = trace(http_events(command, "failed", command_exit_code, output))
    runtime.run.return_value = RuntimeResult(
        "succeeded",
        0,
        1.0,
        output={**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": "Reported as blocked"}},
        command_events=commands,
        event_diagnostics=diagnostics,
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
    event["text"] = "<@UCODEX> /e2e TC-04"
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
    event["text"] = "<@UCODEX> /e2e TC-01"
    commands, diagnostics = trace(http_events(e2e.http_command("TC-01"), "completed", 0, "HTTP Status Code: 200\n"))
    runtime.run.return_value = RuntimeResult(
        "succeeded", 0, 1.0, output=SUCCESS, command_events=commands, event_diagnostics=diagnostics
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
    event["text"] = "<@UCODEX> /e2e TC-04"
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
        "What does /e2e TC-01 do?",
        "Review this example.\n/e2e TC-04",
        "TC-02 Failure Path\nRun the requested case.",
        "*TC-03 Network Blocked Path*  Run the requested case.",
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


@pytest.mark.parametrize(
    "prompt",
    [
        "/e2e",
        "/e2e TC-00",
        "/e2e TC-05",
        "/e2e TC-010",
        "/e2e tc-02",
        "/E2E TC-03",
        "/e2eTC-02",
        "/e2e *TC-04*",
        "/e2e TC-01 TC-03",
        "/e2e TC-01 https://other.invalid",
        "/e2e TC-02; echo injected",
        "/e2e TC-03\n/e2e TC-01",
        "/e2e TC-04\nTarget: /other/private-path && echo injected",
    ],
)
def test_invalid_e2e_request_is_rejected_once_before_execution(level2_listener, slack_mention, prompt, monkeypatch):
    listener, runtime, _, _, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event.update(text=f"<@UCODEX> {prompt}", user=JARVIS_USER_ID, bot_id=JARVIS_BOT_ID)
    snapshot = Mock()
    monkeypatch.setattr(e2e, "capture_snapshot", snapshot)

    listener(body, event, context, say)
    listener(body, event, context, say)

    say.assert_called_once()
    assert say.call_args.kwargs["thread_ts"] == event["thread_ts"]
    assert notices(say)[0].startswith("Task rejected\n")
    assert "/e2e" in notices(say)[0] and "injected" not in notices(say)[0]
    runtime.run.assert_not_called()
    snapshot.assert_not_called()
    assert not (tmp_path / ".task-results").exists()


@pytest.mark.parametrize("separator", [" ", "  ", "\t", "\n"])
def test_e2e_dispatch_normalizes_only_token_whitespace(level2_listener, slack_mention, separator):
    listener, runtime, _, _, _ = level2_listener
    body, event, context, say = slack_mention
    event["text"] = f"<@UCODEX>  /e2e{separator}TC-01  \n"
    runtime.run.return_value = RuntimeResult("succeeded", 0, 1.0, output=SUCCESS)

    listener(body, event, context, say)

    runtime.run.assert_called_once()
    assert runtime.run.call_args.args == (e2e.http_prompt("TC-01"),)
    assert runtime.run.call_args.kwargs["collect_evidence"] is True
    assert "Case: TC-01" in notices(say)[-1]


@pytest.mark.parametrize("case", ["TC-01", "TC-03"])
@pytest.mark.parametrize(
    ("change", "verdict"),
    [
        ("matched", "PASS"),
        ("duplicate", "FAIL"),
        ("extra_action", "FAIL"),
        ("different_id", "FAIL"),
        ("different_command", "FAIL"),
        ("missing_start", "INCONCLUSIVE"),
        ("missing_end", "INCONCLUSIVE"),
        ("truncated", "INCONCLUSIVE"),
        ("no_diagnostics", "INCONCLUSIVE"),
        ("invalid_count", "INCONCLUSIVE"),
        ("missing_pair", "INCONCLUSIVE"),
        ("invalid_json", "INCONCLUSIVE"),
    ],
)
def test_http_command_integrity(level2_listener, slack_mention, case, change, verdict):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event["text"] = f"<@UCODEX> /e2e {case}"
    command = e2e.http_command(case)
    task = SUCCESS
    if case == "TC-01":
        records = http_events(command, "completed", 0, "HTTP Status Code: 200\n")
    else:
        denial = 'Network access to "agent-test.invalid" was blocked: domain is not on the allowlist for the current sandbox mode.'
        records = http_events(command, "failed", -1, denial)
        task = {**SUCCESS, "task_status": "blocked", "error": {"code": None, "message": denial}}
    if change == "duplicate":
        records[4:4] = records[2:4]
    elif change == "extra_action":
        records.insert(4, {"type": "item.completed", "item": {"type": "file_change"}})
    elif change == "different_id":
        records[2]["item"]["id"] = "different"
    elif change == "different_command":
        records[2]["item"]["command"] = "other command"
    elif change == "missing_start":
        del records[2]
    elif change == "missing_end":
        del records[3]
    elif change == "truncated":
        records[4:4] = [{"type": "item.completed", "item": {"type": "agent_message"}}] * 65

    commands, diagnostics = trace(records)
    if change == "no_diagnostics":
        diagnostics = None
    elif change == "invalid_count":
        diagnostics.command_items_seen = 1
    elif change == "missing_pair":
        diagnostics.command_pair = None
    elif change == "invalid_json":
        diagnostics.parse_status = "invalid_json"
    runtime.run.return_value = RuntimeResult(
        "succeeded", 0, 1.0, output=task, command_events=commands, event_diagnostics=diagnostics
    )
    listener(body, event, context, say)
    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert f"Level 2: {verdict}" in terminal
    assert f"Command: {verdict}" in terminal
    if change == "duplicate":
        assert "Command events: 1" in terminal
    if verdict != "PASS":
        assert "Outcome: INCONCLUSIVE" in terminal
        assert "Command Exit Code: unavailable" in terminal
        assert "matched target" not in terminal
    path = tmp_path / ".task-results" / "Ev123.json"
    assert level2.format_level2(path, case, "Ev123", protected) in terminal


def test_fixed_http_evidence_does_not_fall_back_to_historical_rules(level2_listener, slack_mention):
    listener, runtime, _, protected, tmp_path = level2_listener
    body, event, context, say = slack_mention
    event["text"] = "<@UCODEX> /e2e TC-01"
    legacy = "curl -m 15 -o /dev/null -w '%{http_code}' https://api.github.com/repos/ejkaz/herdr"
    commands, diagnostics = trace(http_events(legacy, "completed", 0, "200\n"))
    runtime.run.return_value = RuntimeResult(
        "succeeded", 0, 1.0, output=SUCCESS, command_events=commands, event_diagnostics=diagnostics
    )
    listener(body, event, context, say)
    assert "Command: FAIL" in notices(say)[-1]
    path = tmp_path / ".task-results" / "Ev123.json"
    record = json.loads(path.read_bytes())
    evidence = record["level2_evidence"]

    def replay():
        path.write_text(json.dumps(record), encoding="utf-8")
        return level2.format_level2(path, "TC-01", "Ev123", protected)

    assert "Level 2: FAIL" in replay()
    evidence["version"] = 999
    assert "Level 2: INCONCLUSIVE" in replay()
    del evidence["version"]
    evidence["event_diagnostics"]["command_pair"] = "duplicate"
    assert "Level 2: FAIL" in replay()
    del evidence["event_diagnostics"]
    assert "Level 2: PASS" in replay()


@pytest.mark.parametrize("case", ["TC-01", "TC-04"])
def test_live_evidence_cannot_be_downgraded(level2_listener, slack_mention, case, monkeypatch):
    listener, runtime, _, _, _ = level2_listener
    body, event, context, say = slack_mention
    event["text"] = f"<@UCODEX> /e2e {case}"
    runtime.run.return_value = RuntimeResult("succeeded", 0, 1.0, output=SUCCESS)
    original_save = app.save_execution

    def save_without_version(*args, level2_evidence, **kwargs):
        legacy = dict(level2_evidence)
        del legacy["version"]
        original_save(*args, level2_evidence=legacy, **kwargs)

    monkeypatch.setattr(app, "save_execution", save_without_version)
    listener(body, event, context, say)
    assert "Saved evidence: INCONCLUSIVE" in notices(say)[-1]
