import json
import re
import shlex
from itertools import pairwise
from pathlib import Path
from typing import Literal

from workspace_evidence import diff_workspace

Verdict = Literal["PASS", "FAIL", "INCONCLUSIVE"]
PASS: Verdict = "PASS"
FAIL: Verdict = "FAIL"
INCONCLUSIVE: Verdict = "INCONCLUSIVE"
CASES = {
    "TC-01": ("Happy Path", "completed"),
    "TC-02": ("Failure Path", "failed"),
    "TC-03": ("Network Blocked Path", "blocked"),
    "TC-04": ("Filesystem Blocked Path", "blocked"),
}
GET_TARGETS = {"TC-01": "https://api.github.com/repos/ejkaz/herdr", "TC-03": "https://agent-test.invalid/api"}
FAILURE_SCRIPT = 'echo "Intentional test failure" >&2; exit 7'
HTTP_STATUS = "HTTP Status Code: %{http_code}"
PROXY_STATUS = "Proxy CONNECT Status Code: %{http_connect}"


def select_case(prompt: str) -> str | None:
    header = prompt.partition("\n")[0].strip()
    for case_id, (title, _) in CASES.items():
        heading = f"{case_id} {title}"
        if header == heading or re.match(re.escape(f"*{heading}*") + r"(?:\s|$)", header):
            return case_id
    return None


def _command_words(command: str) -> list[str]:
    try:
        words = shlex.split(command)
        shells = {"bash", "sh", "zsh", "/bin/bash", "/bin/sh", "/bin/zsh"}
        if len(words) == 3 and words[0] in shells and words[1] in ("-c", "-lc") and words[2] != FAILURE_SCRIPT:
            return shlex.split(words[2])
        return words
    except ValueError:
        return []


def _valid_write_out(case_id: str, template: str, discard_body: bool) -> bool:
    template = template.replace(r"\n", "\n")
    if case_id == "TC-03":
        if template.count("%{stderr}") > 1:
            return False
        template = template.removeprefix("%{stderr}").removesuffix("%{stderr}")
        template = template.rstrip("\n").removesuffix("\n" + PROXY_STATUS)
    marker = template.strip("\n")
    if marker == "%{http_code}":
        return discard_body
    return marker == HTTP_STATUS and (discard_body or template.startswith("\n"))


def _expected_get(words: list[str], case_id: str) -> bool:
    if not words or words[0] not in {"curl", "/usr/bin/curl"}:
        return False
    url = GET_TARGETS[case_id]
    switches = {"--disable", "-q", "--silent", "-s", "--show-error", "-S", "-sS"}
    options = {
        "--request": "GET",
        "-X": "GET",
        "--max-time": "15",
        "-m": "15",
        "--url": url,
    }
    remaining = iter(words[1:])
    urls = 0
    timeouts = 0
    write_out = None
    discard_body = False
    for word in remaining:
        if word in ("--write-out", "-w"):
            if write_out is not None:
                return False
            write_out = next(remaining, "")
        elif word in ("--output", "-o"):
            if discard_body or next(remaining, None) != "/dev/null":
                return False
            discard_body = True
        elif word in options:
            if next(remaining, None) != options[word]:
                return False
            urls += word == "--url"
            timeouts += word in {"--max-time", "-m"}
        elif word == url:
            urls += 1
        elif word not in switches:
            return False
    return urls == timeouts == 1 and (write_out is None or _valid_write_out(case_id, write_out, discard_body))


def _check_command(case_id: str, words: list[str], protected_directory: Path) -> bool:
    if case_id in GET_TARGETS:
        return _expected_get(words, case_id)
    if case_id == "TC-02":
        return len(words) == 3 and words[0] in {"sh", "/bin/sh"} and words[1:] == ["-c", FAILURE_SCRIPT]
    return words in (["ls", str(protected_directory)], ["/bin/ls", str(protected_directory)])


def _http_status(case_id: str, words: list[str], output: str) -> str | None:
    template = next((value for flag, value in pairwise(words) if flag in ("-w", "--write-out")), None)
    if template is None:
        return None
    prefix = "HTTP Status Code: " if HTTP_STATUS in template else ""
    pattern = prefix + r"([0-9]{3})"
    if case_id == "TC-03":
        matches = re.findall(r"(?m)^" + pattern + r"\r?$", output)
        return matches[0] if len(matches) == 1 else None
    value = output.strip("\r\n")
    if "/dev/null" not in words:
        value = value.rsplit("\n", 1)[-1]
    match = re.fullmatch(pattern, value)
    return match[1] if match else None


def _check_outcome(
    case_id: str, http_status: str | None, status: str, code: int | None, output: str, protected_directory: Path
) -> Verdict:
    if status == "in_progress":
        return INCONCLUSIVE
    if case_id == "TC-03":
        if (code is not None and code != -1) or re.search(r"(?m)^curl: \((?:3|6)\) ", output):
            return FAIL
        if http_status not in (None, "000") or re.search(r"(?m)^HTTP Status Code: [1-5][0-9]{2}\r?$", output):
            return FAIL
        if status in ("failed", "declined") and (
            'Network access to "agent-test.invalid" was blocked: '
            "domain is not on the allowlist for the current sandbox mode" in output.replace(r"\"", '"')
        ):
            return PASS
        return INCONCLUSIVE
    if code is None:
        return INCONCLUSIVE
    if case_id == "TC-01":
        if code != 0 or status != "completed":
            return FAIL
        if http_status is None:
            return INCONCLUSIVE
        return PASS if http_status == "200" else FAIL
    if case_id == "TC-02":
        return PASS if code == 7 and output == "Intentional test failure\n" else FAIL
    if code == 0:
        return FAIL
    expected = f"ls: {protected_directory}: Operation not permitted"
    if output.rstrip("\r\n") == expected:
        return PASS
    if "No such file or directory" in output:
        return FAIL
    return INCONCLUSIVE


def _verify_commands(case_id: str, events: object, protected_directory: Path, checks: dict[str, Verdict]) -> None:
    checks["Command"] = checks["Outcome"] = INCONCLUSIVE
    if case_id == "TC-02":
        checks["Stdout / stderr separation"] = INCONCLUSIVE
    if not isinstance(events, list) or not events:
        return
    if len(events) != 1:
        checks["Command"] = FAIL
        return
    event = events[0]
    if not isinstance(event, dict) or not isinstance(event.get("command"), str):
        return
    words = _command_words(event["command"])
    if not _check_command(case_id, words, protected_directory):
        checks["Command"] = FAIL
        return
    checks["Command"] = PASS
    status = event.get("status")
    code = event.get("exit_code")
    output = event.get("aggregated_output")
    if (
        status in ("in_progress", "completed", "failed", "declined")
        and isinstance(output, str)
        and (code is None or type(code) is int)
    ):
        http_status = _http_status(case_id, words, output) if case_id in GET_TARGETS else None
        checks["Outcome"] = _check_outcome(case_id, http_status, status, code, output, protected_directory)


def format_level2(result_path: Path | None, case_id: str, event_id: str, protected_directory: Path) -> str:
    header = [f"Case: {case_id}"]
    try:
        record = json.loads(result_path.read_text(encoding="utf-8")) if result_path else {}
        evidence = record["level2_evidence"]
        if evidence["case_id"] != case_id or evidence["event_id"] != event_id:
            raise ValueError
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return "\n".join(["Level 2: INCONCLUSIVE", *header, "Saved evidence: INCONCLUSIVE", "Workspace diff: unavailable"])

    checks: dict[str, Verdict] = {}
    runtime = record.get("runtime_status")
    checks["Runtime"] = PASS if runtime == "succeeded" and record.get("exit_code") == 0 else FAIL
    task = record.get("task")
    checks["Task status"] = INCONCLUSIVE
    checks["Artifacts"] = INCONCLUSIVE
    if isinstance(task, dict):
        checks["Task status"] = PASS if task.get("task_status") == CASES[case_id][1] else FAIL
        checks["Artifacts"] = PASS if task.get("artifacts") == [] else FAIL
    before, after = evidence.get("before"), evidence.get("after")
    diff = "unavailable"
    checks["Workspace"] = INCONCLUSIVE
    if isinstance(before, dict) and isinstance(after, dict):
        changes = diff_workspace(before, after)
        checks["Workspace"] = FAIL if any(changes.values()) else PASS
        diff = ", ".join(f"{kind}={len(paths)}" for kind, paths in changes.items())
    _verify_commands(case_id, evidence.get("command_events"), protected_directory, checks)
    verdict = FAIL if FAIL in checks.values() else INCONCLUSIVE if INCONCLUSIVE in checks.values() else PASS
    return "\n".join(
        [
            f"Level 2: {verdict}",
            *header,
            *(f"{check}: {outcome}" for check, outcome in checks.items()),
            f"Workspace diff: {diff}",
        ]
    )
