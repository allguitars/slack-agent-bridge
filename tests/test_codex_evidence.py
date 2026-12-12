import json
from io import BytesIO
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest

import codex_adapter
from runtime_adapter import CommandEvidence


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
