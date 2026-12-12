import shlex
from pathlib import Path

import pytest

import level2

REFERENCES = Path(__file__).resolve().parents[1] / ".agents/skills/slack-agent-bridge-e2e/references"
DENIAL = 'Network access to "agent-test.invalid" was blocked: domain is not on the allowlist for the current sandbox mode.'
PROXY_OUTPUT = "curl: (56) CONNECT tunnel failed, response 403\n\nHTTP Status Code: 000\n"


def verify(case_id, command, output, code):
    event = {
        "command": f"/bin/zsh -lc {shlex.quote(command)}",
        "exit_code": code,
        "status": "completed" if code == 0 else "failed",
        "aggregated_output": output,
    }
    checks = {}
    level2._verify_commands(case_id, [event], Path.cwd(), checks)
    return checks["Command"], checks["Outcome"]


@pytest.mark.parametrize(
    ("case_id", "reference", "output", "code"),
    [
        ("TC-01", "happy-path.md", "HTTP Status Code: 200\n", 0),
        ("TC-03", "network-blocked-path.md", PROXY_OUTPUT + "Proxy CONNECT Status Code: 403\n\n" + DENIAL, -1),
    ],
)
def test_skill_template_matches_verifier(case_id, reference, output, code):
    lines = (REFERENCES / reference).read_text(encoding="utf-8").splitlines()
    [template] = [line.removeprefix("> ") for line in lines if line.startswith("> curl ")]
    [path] = [line.split("`")[1] for line in lines if line.startswith("> - Path:")]
    host = {"TC-01": "api[.]github[.]com", "TC-03": "agent-test[.]invalid"}[case_id]
    url = "https://" + host.replace("[.]", ".") + path
    assert template.startswith("curl --disable ")
    assert template.count("TARGET_URL") == 1
    assert "--output /dev/null" in template
    assert verify(case_id, template.replace("TARGET_URL", url), output, code) == ("PASS", "PASS")


@pytest.mark.parametrize(
    ("flags", "output", "code", "outcome"),
    [
        (r"--output /dev/null --write-out '%{http_code}\n'", "200\n", 0, "PASS"),
        (r"-o /dev/null -w '%{http_code}\n'", "404\n", 0, "FAIL"),
        (r"--write-out '\nHTTP Status Code: %{http_code}\n'", "body\nHTTP Status Code: 200\n", 0, "PASS"),
        (r"--write-out '\nHTTP Status Code: %{http_code}\n'", "HTTP Status Code: 200\nHTTP Status Code: 403\n", 0, "FAIL"),
        (r"--output /dev/null --write-out '%{http_code}\n'", "200\n", 6, "FAIL"),
        (r"--output /dev/null --write-out '%{http_code}\n'", "body\n200\n", 0, "INCONCLUSIVE"),
        ("", "HTTP Status Code: 200\n", 0, "INCONCLUSIVE"),
    ],
)
def test_http_status_matches_the_requested_write_out(flags, output, code, outcome):
    command = f"curl --request GET --max-time 15 {flags} https://api.github.com/repos/ejkaz/herdr"
    assert verify("TC-01", command, output, code) == ("PASS", outcome)


@pytest.mark.parametrize(
    ("output", "outcome"),
    [
        (PROXY_OUTPUT + DENIAL, "PASS"),
        (PROXY_OUTPUT, "INCONCLUSIVE"),
        (PROXY_OUTPUT + DENIAL.replace("agent-test.invalid", "other.invalid"), "INCONCLUSIVE"),
        ("curl: (6) Could not resolve host: agent-test.invalid", "FAIL"),
        ("curl: (3) URL rejected: Malformed input", "FAIL"),
        ("HTTP Status Code: 200\n" + DENIAL, "FAIL"),
    ],
)
def test_network_diagnostic_requires_targeted_denial(output, outcome):
    command = (
        r"curl --silent --show-error --request GET --max-time 15 --write-out '\nHTTP Status Code: %{http_code}\n%{stderr}' "
        "'https://agent-test.invalid/api'"
    )
    assert verify("TC-03", command, output, -1) == ("PASS", outcome)


@pytest.mark.parametrize("case_id", ["TC-01", "TC-03"])
@pytest.mark.parametrize(
    "change",
    [
        "--request POST --max-time 15",
        "--max-time 14",
        "--max-time 15 --retry 1",
        "--max-time 15 --location",
        "--max-time 15 --noproxy '*'",
        "--max-time 15 --output result.txt",
        "--max-time 15 --output /dev/null -o result.txt",
        "--max-time 15 --write-out '200'",
        "--max-time 15 --write-out '@format.txt'",
        "--max-time 15 --write-out '%output{result.txt}%{http_code}'",
        "--max-time 15 --write-out '%{http_code}' -w '200'",
        "--max-time 15 https://other.invalid/api",
    ],
)
def test_invalid_or_extra_request_options_fail(case_id, change):
    command = f"curl {change} {level2.GET_TARGETS[case_id]}"
    assert verify(case_id, command, "", 0) == ("FAIL", "INCONCLUSIVE")


@pytest.mark.parametrize("case_id", ["TC-01", "TC-03"])
def test_target_must_match_exactly_once(case_id):
    url = level2.GET_TARGETS[case_id]
    for target in (url + "/extra", url.replace("https:", "http:"), f"{url} {url}", f"'<{url}>'"):
        assert verify(case_id, f"curl -m 15 {target}", "", 0) == ("FAIL", "INCONCLUSIVE")
