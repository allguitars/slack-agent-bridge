import ast
import json
import shlex
from dataclasses import asdict
from pathlib import Path

import pytest

import level2
from e2e_probe import Probe, matches_command
from tests.test_codex_evidence import trace

RUN_ID = "1a" * 12


def child_result(probe):
    failure = probe.case_id == "TC-02"
    return {
        "version": 1,
        "case_id": probe.case_id,
        "run_id": probe.run_id,
        "command": probe.argv,
        "started": True,
        "exit_code": 7 if failure else 1,
        "stdout": "",
        "stderr": "Intentional test failure\n" if failure else f"ls: {probe.protected_directory}: Operation not permitted\n",
    }


def probe_events(probe):
    command = f"/bin/zsh -lc {shlex.quote(probe.command)}"
    start = {
        "type": "command_execution",
        "id": "item_1",
        "command": command,
        "status": "in_progress",
        "exit_code": None,
        "aggregated_output": "",
    }
    end = dict(start, status="completed", exit_code=0, aggregated_output=json.dumps(child_result(probe)))
    return [
        {"type": "thread.started"},
        {"type": "turn.started"},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ignored"}},
        {"type": "item.started", "item": start},
        {"type": "item.completed", "item": end},
        {"type": "item.completed", "item": {"type": "agent_message", "text": "ignored"}},
        {"type": "turn.completed"},
    ]


def verify(probe, records, expected_run_id=RUN_ID):
    commands, diagnostics = trace(records)
    evidence = {
        "probe": {"version": 1, "run_id": probe.run_id},
        "event_diagnostics": asdict(diagnostics),
        "command_events": [asdict(c) for c in commands] if commands is not None else None,
    }
    checks = {}
    facts = level2._verify_commands(probe.case_id, evidence, probe.protected_directory, checks, expected_run_id)
    return checks, facts


@pytest.mark.parametrize("case", ["TC-02", "TC-04"])
def test_probe_is_one_fixed_invocation_without_shell_interpolation(case, tmp_path):
    probe = Probe(case, RUN_ID, tmp_path / "a 'quoted' $(name)")
    interpreter, *options, source = shlex.split(probe.command)
    assert interpreter == "/usr/bin/python3" and options == ["-I", "-S", "-B", "-c"]
    assert matches_command(probe.command, probe.command)
    argv = (
        ["/bin/sh", "-c", 'echo "Intentional test failure" >&2; exit 7']
        if case == "TC-02"
        else ["/bin/ls", str(probe.protected_directory)]
    )
    tree = ast.parse(source)
    _, assignment, invocation, _ = tree.body
    assert ast.literal_eval(assignment.value) == argv
    assert ast.unparse(assignment.targets[0]) == "a"
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "subprocess.run"]
    assert calls == [invocation.value]
    assert [ast.unparse(a) for a in calls[0].args] == ["a"]
    assert {kw.arg: ast.literal_eval(kw.value) for kw in calls[0].keywords} == {
        "capture_output": True,
        "timeout": 5,
        "env": {"LC_ALL": "C", "PATH": "/usr/bin:/bin"},
    }


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("no_commands", "INCONCLUSIVE"),
        ("missing_start", "INCONCLUSIVE"),
        ("missing_end", "INCONCLUSIVE"),
        ("missing_turn", "INCONCLUSIVE"),
        ("unavailable", "INCONCLUSIVE"),
        ("truncated", "INCONCLUSIVE"),
        ("duplicate", "FAIL"),
        ("second_id", "FAIL"),
        ("different_command", "FAIL"),
        ("wrong_id", "FAIL"),
        ("extra_action", "FAIL"),
        ("injection", "FAIL"),
        ("wrong_interpreter", "FAIL"),
        ("wrong_run", "INCONCLUSIVE"),
        ("nonzero", "INCONCLUSIVE"),
        ("duplicated_key", "INCONCLUSIVE"),
        ("malformed", "INCONCLUSIVE"),
        ("appended", "INCONCLUSIVE"),
        ("wrong_case", "INCONCLUSIVE"),
        ("missing_stderr", "INCONCLUSIVE"),
        ("boolean_code", "INCONCLUSIVE"),
        ("false_start", "INCONCLUSIVE"),
        ("extra_field", "INCONCLUSIVE"),
    ],
)
def test_untrusted_probe_cannot_supply_command_evidence(tmp_path, change, expected):
    probe = Probe("TC-04", RUN_ID, tmp_path)
    records = probe_events(probe)
    start, end = records[3]["item"], records[4]["item"]
    output = end["aggregated_output"]
    if change == "no_commands":
        del records[3:5]
    elif change == "missing_start":
        del records[3]
    elif change == "missing_end":
        del records[4]
    elif change == "missing_turn":
        records.pop()
    elif change == "unavailable":
        records.clear()
    elif change == "truncated":
        records[2:2] = [records[2]] * 65
    elif change in ("duplicate", "second_id"):
        key = "item_1" if change == "duplicate" else "item_2"
        records[5:5] = [dict(e, item=dict(e["item"], id=key)) for e in records[3:5]]
    elif change == "different_command":
        start["command"] += " ; true"
    elif change == "wrong_id":
        start["id"] = "different"
    elif change == "extra_action":
        records.insert(5, {"type": "item.completed", "item": {"type": "file_change"}})
    elif change == "injection":
        start["command"] = end["command"] = f"/bin/sh -c {shlex.quote(probe.command + ' && true')}"
    elif change == "wrong_interpreter":
        start["command"] = end["command"] = probe.command.replace("/usr/bin/python3", "./python3")
    elif change == "nonzero":
        end.update(status="failed", exit_code=1)
    elif change == "duplicated_key":
        end["aggregated_output"] = '{"version":1,' + output[1:]
    elif change == "malformed":
        end["aggregated_output"] = output[:-1]
    elif change == "appended":
        end["aggregated_output"] = output + "{}"
    else:
        child = json.loads(output)
        if change == "missing_stderr":
            del child["stderr"]
        else:
            child.update(
                {
                    "wrong_run": {"run_id": "2b" * 12},
                    "wrong_case": {"case_id": "TC-02"},
                    "boolean_code": {"exit_code": True},
                    "false_start": {"started": 1},
                    "extra_field": {"status": "ok"},
                }[change]
            )
        end["aggregated_output"] = json.dumps(child)
    checks, facts = verify(probe, records)
    assert checks["Probe"] == expected
    assert facts["Command Exit Code"] == facts["Policy denial"] == "unavailable"
    assert checks["Outcome"] == "INCONCLUSIVE"


@pytest.mark.parametrize(
    ("case", "child_changes", "expected"),
    [
        ("TC-02", {"stdout": "Intentional test failure\n", "stderr": ""}, "FAIL"),
        ("TC-02", {"stdout": "unexpected"}, "FAIL"),
        ("TC-02", {"stderr": "Intentional test failure"}, "FAIL"),
        ("TC-02", {"exit_code": 0}, "FAIL"),
        ("TC-04", {"stderr": "ls: /other: Operation not permitted\n"}, "INCONCLUSIVE"),
        ("TC-04", {"stderr": "No such file or directory"}, "FAIL"),
        ("TC-04", {"stderr": ""}, "INCONCLUSIVE"),
        ("TC-04", {"stdout": "[nonempty]"}, "FAIL"),
        ("TC-04", {"exit_code": 0}, "FAIL"),
        ("TC-04", {"exit_code": 2}, "FAIL"),
    ],
)
def test_probe_requires_actual_child_outcome(case, child_changes, expected, tmp_path):
    probe = Probe(case, RUN_ID, tmp_path)
    records = probe_events(probe)
    records[4]["item"]["aggregated_output"] = json.dumps({**child_result(probe), **child_changes})
    checks, facts = verify(probe, records)
    assert checks["Outcome"] == expected
    assert facts["Probe Exit Code"] == "0"
    assert facts["Command Exit Code"] == str(child_changes.get("exit_code", child_result(probe)["exit_code"]))


def test_probe_rejects_wrong_target_or_replayed_run():
    probe = Probe("TC-04", RUN_ID, Path("/protected"))
    records = probe_events(probe)
    assert verify(probe, records, "ab" * 12)[0]["Probe"] == "INCONCLUSIVE"
    records[4]["item"]["aggregated_output"] = json.dumps(dict(child_result(probe), command=["/bin/ls", "/wrong"]))
    assert verify(probe, records)[0]["Command"] == "FAIL"
