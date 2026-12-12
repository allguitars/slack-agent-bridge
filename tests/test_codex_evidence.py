import json
from dataclasses import asdict
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

import codex_adapter
from runtime_adapter import CommandEvidence, EventDiagnostics


def event(event_type, item_id, status, exit_code, output=""):
    return {
        "type": event_type,
        "item": {
            "id": item_id,
            "type": "command_execution",
            "command": "printf 'test'",
            "status": status,
            "exit_code": exit_code,
            "aggregated_output": output,
        },
    }


def test_command_evidence_keeps_pending_and_terminal_events():
    records = [
        event("item.started", "first", "in_progress", None),
        event("item.completed", "first", "failed", 17, "stdout line\nstderr line\n"),
        event("item.completed", "second", "declined", None, "policy reason"),
        event("item.started", "third", "in_progress", None),
        {"type": "item.completed", "item": {"type": "agent_message", "text": "not process evidence"}},
    ]
    stream = BytesIO("\n".join(map(json.dumps, records)).encode())

    assert codex_adapter._read_command_events(stream) == (
        CommandEvidence("printf 'test'", "failed", 17, "stdout line\nstderr line\n"),
        CommandEvidence("printf 'test'", "declined", None, "policy reason"),
        CommandEvidence("printf 'test'", "in_progress", None, ""),
    )


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"", None),
        (b'{"type":"thread.started"}\n{', None),
        (b'"wrong record type"', None),
        (b"\xff", None),
        (b'{"type":"item.completed","item":{"type":"command_execution"}}', None),
        (b'{"type":"thread.started"}\n{"type":"turn.completed"}\n', ()),
    ],
)
def test_command_evidence_availability(data, expected):
    assert codex_adapter._read_command_events(BytesIO(data)) == expected


def trace(records):
    stream = BytesIO(b"\n".join(json.dumps(record).encode() for record in records))
    diagnostics = EventDiagnostics()
    commands = codex_adapter._read_command_events(stream, diagnostics=diagnostics)
    return commands, diagnostics


def test_tc04_jsonl_without_commands_keeps_only_observed_event_shapes():
    commands, diagnostics = trace(
        [
            {"type": "thread.started", "thread_id": "private-thread"},
            {"type": "turn.started"},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "ls /private/path"}},
            {"type": "item.completed", "item": {"type": "agent_message", "text": "Operation not permitted"}},
            {"type": "turn.completed", "usage": {"output_tokens": 5}},
        ]
    )
    assert commands == ()
    assert diagnostics.parse_status == "no_matching_commands"
    assert diagnostics.lines_read == 5
    assert diagnostics.command_items_seen == 0
    assert diagnostics.events == [
        {"type": "thread.started"},
        {"type": "turn.started"},
        {"type": "item.completed", "item_type": "agent_message"},
        {"type": "item.completed", "item_type": "agent_message"},
        {"type": "turn.completed"},
    ]


def test_tc02_jsonl_has_two_command_records_and_one_command_with_merged_output():
    records = [
        event("item.started", "a", "in_progress", None),
        event("item.completed", "a", "failed", 7, "Intentional test failure\n"),
    ]
    for record in records:
        record["item"]["command"] = """sh -c 'echo "Intentional test failure" >&2; exit 7'"""
    commands, diagnostics = trace(records)
    assert len(commands) == 1 and commands[0].exit_code == 7
    assert diagnostics.parse_status == "parsed"
    assert diagnostics.command_items_seen == 2
    assert [row["item_output_fields"] for row in diagnostics.events] == [
        {"aggregated_output": "empty"},
        {"aggregated_output": "text"},
    ]
    assert "Intentional test failure" not in json.dumps(asdict(diagnostics))


def test_unmatched_and_unknown_events_do_not_expose_payload_or_change_command_evidence():
    updated = event("item.updated", "private-id", "private-status", 7, "private-output")
    updated["item"].update(stdout="", stderr="private-stderr", standard_output=None, standard_error={"secret": "private"})
    commands, diagnostics = trace(
        [
            updated,
            {"type": "private-event", "item": {"type": "private-item", "text": "private-text"}, "stdout": "private-data"},
            {"type": "error", "message": "private-error"},
        ]
    )
    assert commands == ()
    assert diagnostics.parse_status == "no_matching_commands"
    assert diagnostics.command_items_seen == 1
    assert diagnostics.events[0]["item_output_fields"] == {
        "aggregated_output": "text",
        "stdout": "empty",
        "stderr": "text",
        "standard_output": "null",
        "standard_error": "other",
    }
    assert diagnostics.events[1] == {"type": "unknown", "item_type": "unknown", "output_fields": {"stdout": "text"}}
    assert "private" not in json.dumps(asdict(diagnostics))


@pytest.mark.parametrize(
    ("data", "expected", "lines"),
    [
        (b"", "empty", 0),
        (b'{"type":"thread.started"}\n{', "invalid_json", 2),
        (b"null", "invalid_event", 1),
        (b'{"type":"item.completed","item":null}', "invalid_item", 1),
        (b'{"type":"item.completed","item":{"type":"command_execution"}}', "invalid_command_fields", 1),
        (json.dumps(event("item.completed", "a", "failed", True)).encode(), "invalid_exit_code", 1),
        (json.dumps(event("item.completed", "a", "in_progress", None)).encode(), "invalid_command_state", 1),
    ],
)
def test_diagnostics_distinguish_unavailable_stream_from_no_matching_commands(data, expected, lines):
    diagnostics = EventDiagnostics()
    assert codex_adapter._read_command_events(BytesIO(data), diagnostics=diagnostics) is None
    assert diagnostics.parse_status == expected
    assert diagnostics.lines_read == lines


def test_trace_limit_does_not_truncate_command_parsing():
    limit = codex_adapter.EVENT_TRACE_LIMIT
    commands, diagnostics = trace([{"type": "item.updated"}] * limit + [event("item.completed", "last", "completed", 0)])
    assert len(diagnostics.events) == limit
    assert diagnostics.truncated
    assert diagnostics.lines_read == limit + 1
    assert diagnostics.command_items_seen == 1
    assert len(commands) == 1 and commands[0].exit_code == 0


@pytest.mark.parametrize("collect_evidence", [False, True])
@pytest.mark.parametrize("runtime_exit", [0, 1])
def test_codex_diagnostics_are_saved_only_on_nonzero_exit(monkeypatch, tmp_path, collect_evidence, runtime_exit):
    adapter = codex_adapter.CodexAdapter(
        executable="/bin/codex",
        workspace=tmp_path,
        bridge_dir=tmp_path / "bridge",
        schema_path=tmp_path / "schema.json",
        domains={"example.com": "allow"},
    )
    process = MagicMock(returncode=runtime_exit)
    process.__enter__.return_value = process
    popen = Mock(return_value=process)
    monkeypatch.setattr(codex_adapter.subprocess, "Popen", popen)

    def communicate(_prompt, *, timeout):
        argv = popen.call_args.args[0]
        result_path = Path(argv[argv.index("--output-last-message") + 1])
        result_path.write_text('{"some":"output"}', encoding="utf-8")
        assert "--json" in argv
        records = [
            event("item.completed", "test", "failed", -1, "proxy denied host"),
            {"type": "error", "message": "HTTP 429 at https://api.example.com/?key=synthetic-key"},
            {"type": "turn.failed", "error": {"message": "second error"}},
        ]
        popen.call_args.kwargs["stdout"].write("\n".join(map(json.dumps, records)).encode())
        popen.call_args.kwargs["stderr"].write(
            b"Connection failed at /home/example/private.json\nAuthorization: Bearer synthetic-token\n"
            b"Key sk-synthetic123456 belongs to account@example.com\n"
        )

    process.communicate.side_effect = communicate
    result = adapter.run("task", on_start=Mock(), collect_evidence=collect_evidence)

    assert result.runtime_status == ("failed" if runtime_exit else "succeeded")
    assert result.output == (None if runtime_exit else {"some": "output"})
    expected = (CommandEvidence("printf 'test'", "failed", -1, "proxy denied host"),)
    assert result.command_events == (expected if collect_evidence else None)
    if collect_evidence:
        assert result.event_diagnostics.parse_status == "parsed"
        assert result.event_diagnostics.lines_read == 3
        assert "synthetic" not in json.dumps(asdict(result.event_diagnostics))
    else:
        assert result.event_diagnostics is None
    if runtime_exit:
        assert result.diagnostics is not None
        assert result.diagnostics.stderr == (
            "Connection failed at [redacted path]\n[redacted field]\nKey [redacted] belongs to [redacted]"
        )
        assert result.diagnostics.first_jsonl_error == "HTTP 429 at [redacted URL]"
        assert result.diagnostics.structured_output == "parseable"
    else:
        assert result.diagnostics is None
    argv = popen.call_args.args[0]
    assert not Path(argv[argv.index("--output-last-message") + 1]).parent.exists()
    assert popen.call_args.kwargs["stdout"].closed and popen.call_args.kwargs["stderr"].closed


@pytest.mark.parametrize(("data", "expected"), [(None, "missing"), (b"{", "unparseable"), (b"\xff", "unparseable")])
def test_failure_diagnostics_tracks_missing_or_invalid_result(tmp_path, data, expected):
    path = tmp_path / "result.json"
    if data is not None:
        path.write_bytes(data)
    events = BytesIO(b'{\n{"type":"turn.failed","error":{"message":"Request failed"}}\n')
    diagnostic = codex_adapter._failure_diagnostics(BytesIO(), events, path)
    assert diagnostic.structured_output == expected
    assert diagnostic.first_jsonl_error == "Request failed"
    assert diagnostic.stderr is None
