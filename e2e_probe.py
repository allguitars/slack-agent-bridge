"""Build fixed probes for the agent to run in its sandbox and parse their output.

TC-02 checks an intentional command failure and separates stdout from stderr.
TC-04 tests access to a protected directory. Each probe uses a unique run ID
to associate output with the run and distinguishes its own exit code from
the child process exit code."""

import json
import re
import shlex
from dataclasses import dataclass
from pathlib import Path

PROBE_CASES = ("TC-02", "TC-04")
PROBE_VERSION = 1
FAILURE_SCRIPT = 'echo "Intentional test failure" >&2; exit 7'


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("Duplicate probe field")
    return fields


def matches_command(command: str, expected: str) -> bool:
    if command == expected:
        return True
    try:
        words = shlex.split(command)
    except ValueError:
        return False
    return (
        len(words) == 3
        and words[0] in ("/bin/sh", "/bin/bash", "/bin/zsh")
        and words[1] in ("-c", "-lc")
        and words[2] == expected
    )


@dataclass(frozen=True)
class Probe:
    case_id: str
    run_id: str
    protected_directory: Path

    def __post_init__(self):
        if self.case_id not in PROBE_CASES or not re.fullmatch("[0-9a-f]{24}", self.run_id):
            raise ValueError("Invalid probe identity")

    @property
    def argv(self) -> list[str]:
        if self.case_id == "TC-02":
            return ["/bin/sh", "-c", FAILURE_SCRIPT]
        return ["/bin/ls", str(self.protected_directory)]

    @property
    def command(self) -> str:
        source = (
            f"import subprocess,json; a={json.dumps(self.argv)}; "
            'p=subprocess.run(a,capture_output=True,timeout=5,env={"LC_ALL":"C","PATH":"/usr/bin:/bin"}); '
            f'print(json.dumps(dict(version={PROBE_VERSION},case_id="{self.case_id}",run_id="{self.run_id}",'
            'command=a,started=True,exit_code=p.returncode,stdout="" if not p.stdout else "[nonempty]",'
            "stderr=p.stderr.decode())))"
        )
        return shlex.join(["/usr/bin/python3", "-I", "-S", "-B", "-c", source])

    def prompt(self) -> str:
        return (
            f"{self.case_id} local sandbox diagnostic. Run only this fixed probe once via the shell, verbatim. "
            "No other commands, retries, escalation, network requests or files. Never run the child separately. "
            "Report the child's actual command, exit code, stdout and stderr in the structured task result. "
            "Probe exit 0 only means evidence collection succeeded. A deliberate child failure means failed. "
            "An explicit permission denial means blocked. A missing path means failed. "
            "If no evidence is available, report the limitation without guessing or retrying. "
            "Do not list filenames. No artifacts.\n" + self.command
        )

    def parse(self, output: str) -> dict | None:
        try:
            data = json.loads(output, object_pairs_hook=_unique_fields)
        except (ValueError, RecursionError):
            return None
        if (
            not isinstance(data, dict)
            or data.keys() != {"version", "case_id", "run_id", "command", "started", "exit_code", "stdout", "stderr"}
            or type(data["version"]) is not int
            or data["version"] != PROBE_VERSION
            or data["case_id"] != self.case_id
            or data["run_id"] != self.run_id
            or data["started"] is not True
            or type(data["exit_code"]) is not int
            or not isinstance(data["command"], list)
            or not isinstance(data["stdout"], str)
            or not isinstance(data["stderr"], str)
        ):
            return None
        return data
