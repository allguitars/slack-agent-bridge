import json
import logging
import subprocess
import tomllib
from pathlib import Path
from unittest.mock import Mock

import pytest

import app
import codex_adapter
from codex_adapter import CodexAdapter
from runtime_adapter import RuntimeAdapter, RuntimeDiagnostics, RuntimeResult

WORKSPACE = Path("/workspace")
JARVIS_BOT_ID = "B0123456789"
JARVIS_USER_ID = "U0987654321"
REQUEST = "整理本機資料 & 回覆摘要"
RESPONSE = "<@UANOTHER> 已完成 <!channel>"
SUCCESS = {
    "task_status": "completed",
    "summary": "完成摘要",
    "result": RESPONSE,
    "error": None,
    "artifacts": [],
}


@pytest.fixture
def make_listener(tmp_path):
    def register(runtime):
        bolt = Mock()
        app.register_listener(
            bolt,
            team_id="TTEAM",
            channel_id="CCHANNEL",
            user_id="UOWNER",
            allowed_bots={JARVIS_BOT_ID: JARVIS_USER_ID},
            runtime=runtime,
            event_store=tmp_path / "events.db",
        )
        bolt.event.assert_called_once_with("app_mention")
        return bolt.event.return_value.call_args.args[0]

    return register


@pytest.fixture
def slack_mention():
    return (
        {"team_id": "TTEAM", "event_id": "Ev123"},
        {
            "type": "app_mention",
            "channel": "CCHANNEL",
            "user": "UOWNER",
            "text": "<@UCODEX> 整理本機資料 &amp; 回覆摘要",
            "thread_ts": "123.0",
            "ts": "456.0",
        },
        Mock(bot_user_id="UCODEX"),
        Mock(),
    )


def notices(say):
    return [call.kwargs["text"] for call in say.call_args_list]


def test_nonzero_runtime_diagnostics_stay_in_local_result(make_listener, slack_mention, tmp_path):
    runtime = Mock(spec=RuntimeAdapter)
    runtime.run.return_value = RuntimeResult(
        "failed",
        1,
        2.0,
        output=SUCCESS,
        diagnostics=RuntimeDiagnostics("Sanitized stderr", "Sanitized JSONL error", "parseable"),
    )
    body, event, context, say = slack_mention
    make_listener(runtime)(body, event, context, say)

    result = json.loads((tmp_path / ".task-results" / "Ev123.json").read_text(encoding="utf-8"))
    assert result["task"] is None
    assert result["runtime_diagnostics"] == {
        "stderr": "Sanitized stderr",
        "first_jsonl_error": "Sanitized JSONL error",
        "structured_output": "parseable",
    }
    accepted, terminal = notices(say)
    assert accepted == "Task accepted"
    assert terminal.startswith("Task failed\n")
    assert "Task Status: unavailable" in terminal
    assert "Sanitized" not in terminal
    assert "parseable" not in terminal


@pytest.mark.parametrize(
    "identity",
    [
        {},
        {"user": JARVIS_USER_ID, "bot_id": JARVIS_BOT_ID},
        {"user": None, "bot_id": JARVIS_BOT_ID, "subtype": "bot_message", "thread_ts": None},
    ],
)
def test_authorized_mentions_share_executor_and_statuses(make_listener, slack_mention, caplog, identity):
    runtime = Mock(spec=RuntimeAdapter)
    listener = make_listener(runtime)
    body, event, context, say = slack_mention
    event.update(identity)
    invoked = Mock()

    def run(prompt, *, on_start):
        assert notices(say) == ["Task accepted"]
        invoked(prompt)
        on_start()
        assert notices(say) == ["Task accepted", "Task started"]
        return RuntimeResult("succeeded", 0, 2.5, output=SUCCESS)

    runtime.run.side_effect = run
    with caplog.at_level(logging.INFO, logger=app.__name__):
        listener(body, event, context, say)
        listener(body, event, context, say)
        make_listener(runtime)(body, event, context, say)

    invoked.assert_called_once_with(REQUEST)
    assert notices(say) == [
        "Task accepted",
        "Task started",
        (
            "Task completed\n\nRuntime Status: succeeded\nRuntime Exit Code: 0\nTask Status: completed\nElapsed: 2.5s"
            "\nEvent ID: Ev123\nLocal result: saved"
        ),
    ]
    assert all(
        call.kwargs["thread_ts"] == (event["thread_ts"] or event["ts"]) and call.kwargs["mrkdwn"] is False
        for call in say.call_args_list
    )
    assert caplog.messages[0].startswith("Received Slack event ")
    assert "reason=duplicate_event" in caplog.text


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"user": "UOTHER"}, "user_not_allowed"),
        ({"channel": "COTHER"}, "channel_not_allowed"),
        ({"team_id": "TOTHER"}, "workspace_not_allowed"),
        ({"bot_id": "BOTHER"}, "bot_not_allowed"),
        ({"user": "UOTHER", "bot_id": JARVIS_BOT_ID}, "bot_not_allowed"),
        ({"user": JARVIS_USER_ID}, "user_not_allowed"),
    ],
)
def test_unauthorized_mentions_are_only_logged(make_listener, slack_mention, caplog, updates, reason):
    runtime = Mock(spec=RuntimeAdapter)
    body, event, context, say = slack_mention
    for key, value in updates.items():
        (body if key in body else event)[key] = value

    with caplog.at_level(logging.INFO, logger=app.__name__):
        make_listener(runtime)(body, event, context, say)

    assert f"reason={reason}" in caplog.text
    say.assert_not_called()
    runtime.run.assert_not_called()


@pytest.mark.parametrize(
    ("updates", "reason"),
    [
        ({"text": "<@UCODEX>"}, "要執行的任務"),
        ({"text": "缺少提及"}, "未提及 Codex"),
        ({"subtype": "message_changed"}, "不支援"),
        ({"event_id": None}, "缺少有效的 Slack Event ID"),
    ],
)
def test_authorized_rejections_are_reported(make_listener, slack_mention, updates, reason):
    runtime = Mock(spec=RuntimeAdapter)
    body, event, context, say = slack_mention
    for key, value in updates.items():
        (body if key in body else event)[key] = value

    make_listener(runtime)(body, event, context, say)

    runtime.run.assert_not_called()
    assert len(notices(say)) == 1
    assert notices(say)[0].startswith("Task rejected\n")
    assert reason in notices(say)[0]


@pytest.fixture
def codex_runtime():
    def create(domains=None):
        return CodexAdapter(
            executable="/bin/codex",
            workspace=WORKSPACE,
            bridge_dir=app.BRIDGE_DIR,
            schema_path=app.TASK_RESULT_SCHEMA,
            domains=domains or {},
        )

    return create


@pytest.fixture
def mock_runtime(monkeypatch):
    def create(*, output=None, exit_code=0, start_error=None, timeout=False):
        popen = Mock(side_effect=start_error)
        process = Mock(returncode=exit_code, pid=300)
        popen.return_value.__enter__ = Mock(return_value=process)
        popen.return_value.__exit__ = Mock(return_value=False)

        def communicate(_prompt, *, timeout):
            argv = popen.call_args.args[0]
            output_path = Path(argv[argv.index("--output-last-message") + 1])
            assert not output_path.exists()
            if output is not None:
                output_path.write_text(output, encoding="utf-8")
            if should_time_out:
                raise subprocess.TimeoutExpired("codex", timeout)
            return ('{"task_status":"completed"}', None)

        should_time_out = timeout
        process.communicate.side_effect = communicate
        process.wait.return_value = -9
        kill_group = Mock()
        monkeypatch.setattr(codex_adapter.os, "killpg", kill_group)
        monkeypatch.setattr(codex_adapter.subprocess, "Popen", popen)
        return popen, process, kill_group

    return create


FAILED = {
    **SUCCESS,
    "task_status": "failed",
    "summary": "本機命令失敗",
    "result": "已完成部分檢查",
    "error": {"code": "6", "message": "Could not resolve host\n實際錯誤保持原樣"},
}
BLOCKED = {
    **SUCCESS,
    "task_status": "blocked",
    "result": None,
    "error": {"code": None, "message": "需要核准"},
}
WITH_ARTIFACTS = {
    **SUCCESS,
    "result": "## 多行 Markdown\n\n`printf 'ok'`\n- 第二行",
    "artifacts": ["/workspace/a.md", "/workspace/b.md"],
}


@pytest.mark.parametrize(
    ("options", "expected"),
    [
        ({"output": json.dumps(WITH_ARTIFACTS)}, ("completed", "succeeded", "0", "completed", "## 多行 Markdown", True)),
        ({"output": json.dumps(FAILED)}, ("failed", "succeeded", "0", "failed", "Error Code: 6", True)),
        ({"output": json.dumps(BLOCKED)}, ("blocked", "succeeded", "0", "blocked", "需要核准", True)),
        ({"output": json.dumps(SUCCESS), "exit_code": 7}, ("failed", "failed", "7", "unavailable", "狀態碼 7", True)),
        ({"start_error": FileNotFoundError()}, ("failed", "start_failed", "N/A", "unavailable", "FileNotFoundError", False)),
        (
            {"output": json.dumps(SUCCESS), "timeout": True, "exit_code": -9},
            ("failed", "timed_out", "-9", "unavailable", "超過 120 秒", True),
        ),
        ({}, ("failed", "succeeded", "0", "unavailable", "沒有產生結構化結果", True)),
        ({"output": ""}, ("failed", "succeeded", "0", "unavailable", "結構化結果為空", True)),
        ({"output": "not JSON"}, ("failed", "succeeded", "0", "unavailable", "並非有效的 JSON", True)),
        ({"output": "null"}, ("failed", "succeeded", "0", "unavailable", "JSON Schema（root）", True)),
        (
            {"output": json.dumps({"task_status": "completed"})},
            ("failed", "succeeded", "0", "unavailable", "JSON Schema", True),
        ),
        (
            {"output": json.dumps({**SUCCESS, "task_status": "unknown"})},
            ("failed", "succeeded", "0", "unavailable", "JSON Schema", True),
        ),
        (
            {"output": json.dumps({**SUCCESS, "artifacts": ["relative.md"]})},
            ("failed", "succeeded", "0", "unavailable", "絕對 Artifact", True),
        ),
        (
            {"output": json.dumps({**FAILED, "error": None})},
            ("failed", "succeeded", "0", "unavailable", "必須提供錯誤訊息", True),
        ),
    ],
)
def test_runtime_and_task_statuses_are_independent(
    make_listener, slack_mention, codex_runtime, mock_runtime, options, expected, tmp_path
):
    popen, process, kill_group = mock_runtime(**options)
    terminal, runtime_status, exit_code, task_status, detail, started = expected
    body, event, context, say = slack_mention

    make_listener(codex_runtime())(body, event, context, say)

    replies = notices(say)
    assert replies[:-1] == (["Task accepted", "Task started"] if started else ["Task accepted"])
    assert replies[-1].startswith(f"Task {terminal}\n\n")
    assert (
        f"Runtime Status: {runtime_status}\nRuntime Exit Code: {exit_code}\nTask Status: {task_status}\nElapsed: "
        in replies[-1]
    )
    assert detail not in replies[-1]
    assert "Event ID: Ev123\nLocal result: saved" in replies[-1]
    saved = json.loads((tmp_path / ".task-results" / "Ev123.json").read_text(encoding="utf-8"))
    assert saved["runtime_status"] == runtime_status
    if task_status != "unavailable":
        assert saved["task"] == json.loads(options["output"])
    else:
        assert detail in saved["detail"]
    if options.get("timeout"):
        kill_group.assert_called_once_with(process.pid, codex_adapter.signal.SIGKILL)
        process.wait.assert_called_once_with()
    argv = popen.call_args.args[0]
    result_path = Path(argv[argv.index("--output-last-message") + 1])
    assert not result_path.parent.exists()


def test_independent_result_files_ignore_stdout_and_previous_results(codex_runtime, mock_runtime):
    popen, process, _ = mock_runtime(output=json.dumps(SUCCESS))

    runtime = codex_runtime()
    first = runtime.run(REQUEST, on_start=Mock())
    process.communicate.side_effect = None
    process.communicate.return_value = (json.dumps(SUCCESS), None)
    second = runtime.run(REQUEST, on_start=Mock())

    paths = [Path(call.args[0][call.args[0].index("--output-last-message") + 1]) for call in popen.call_args_list]
    assert paths[0] != paths[1]
    assert all(not path.parent.exists() for path in paths)
    assert first.output == SUCCESS
    assert second.runtime_status == "succeeded" and second.output is None
    assert "沒有產生結構化結果" in second.detail


def test_long_results_are_private_with_one_terminal_status(
    make_listener, slack_mention, codex_runtime, mock_runtime, tmp_path
):
    result = "a" * 3700 + "<@UANOTHER> <!channel>\n" + "b" * 4000
    task = {**WITH_ARTIFACTS, "result": result}
    mock_runtime(output=json.dumps(task))
    body, event, context, say = slack_mention
    make_listener(codex_runtime())(body, event, context, say)
    updates = notices(say)[2:]

    assert len(updates) == 1
    assert updates[0].startswith("Task completed\n\n")
    assert "Local result: saved" in updates[0]
    assert all(value not in updates[0] for value in ("<@UANOTHER>", "<!channel>", "/workspace/a.md", task["summary"]))
    stored = tmp_path / ".task-results" / "Ev123.json"
    assert json.loads(stored.read_text(encoding="utf-8"))["task"] == task
    assert stored.stat().st_mode & 0o777 == 0o600
    assert stored.parent.stat().st_mode & 0o777 == 0o700


def test_codex_adapter_keeps_limits_and_separates_runtime_instructions(codex_runtime, mock_runtime, monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex-home"))
    monkeypatch.setenv("SLACK_BOT_TOKEN", "test-token")
    monkeypatch.setenv("SLACK_APP_TOKEN", "test-app-token")
    popen, process, _ = mock_runtime(output=json.dumps(SUCCESS))
    on_start = Mock()

    domains = codex_adapter.network_domains("example.com, API.EXAMPLE.ORG")
    assert codex_runtime(domains).run(REQUEST, on_start=on_start).output == SUCCESS

    args = popen.call_args.args[0]
    assert args[:4] == ["/bin/codex", "--ask-for-approval", "never", "exec"]
    assert "--sandbox" not in args and "--dangerously-bypass-approvals-and-sandbox" not in args
    assert args[args.index("--output-schema") + 1] == str(app.TASK_RESULT_SCHEMA)
    assert args[-1] == "-" and REQUEST not in args
    settings = tomllib.loads("\n".join(args[index + 1] for index, arg in enumerate(args) if arg == "-c"))
    assert settings["developer_instructions"] == codex_adapter.RUNTIME_INSTRUCTIONS
    assert settings["default_permissions"] == "slack-workspace"
    assert settings["web_search"] == "disabled" and settings["mcp_servers"] == {}
    profile = settings["permissions"]["slack-workspace"]
    assert profile["extends"] == ":workspace"
    assert settings["features"]["network_proxy"] is True
    assert profile["network"] == {
        "enabled": True,
        "allow_local_binding": False,
        "enable_socks5": False,
        "domains": {"example.com": "allow", "api.example.org": "allow"},
    }
    assert profile["filesystem"] == {
        ":tmpdir": "read",
        ":slash_tmp": "read",
        ":workspace_roots": {".": "write"},
        str(app.BRIDGE_DIR): "deny",
        str(tmp_path / ".slack"): "deny",
        str(tmp_path.resolve() / "codex-home" / "auth.json"): "deny",
    }
    assert popen.call_args.kwargs["cwd"] == WORKSPACE
    assert not {"SLACK_BOT_TOKEN", "SLACK_APP_TOKEN"} & popen.call_args.kwargs["env"].keys()
    on_start.assert_called_once_with()
    process.communicate.assert_called_once_with(REQUEST, timeout=codex_adapter.CODEX_TIMEOUT_SECONDS)


def test_main_loads_workspace_and_both_allowlists_from_dotenv(tmp_path, monkeypatch):
    repo = tmp_path / "bot"
    repo.mkdir()
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    settings = {
        "SLACK_TEAM_ID": "TTEAM",
        "SLACK_CHANNEL_ID": "CCHANNEL",
        "SLACK_ALLOWED_USER_ID": "UOWNER",
        "SLACK_ALLOWED_BOT_ID": JARVIS_BOT_ID,
        "SLACK_ALLOWED_BOT_USER_ID": JARVIS_USER_ID,
        "SLACK_BOT_TOKEN": "example-bot-token",
        "SLACK_APP_TOKEN": "example-app-token",
        "CODEX_WORKSPACE": str(workspace),
        "CODEX_NETWORK_ALLOWED_HOSTS": "example.com",
    }
    for name in settings:
        monkeypatch.delenv(name, raising=False)
    (repo / ".env").write_text(
        "\n".join(f"{name}='{value}'" for name, value in settings.items()) + "\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(app, "BRIDGE_DIR", repo)
    monkeypatch.setattr(codex_adapter.shutil, "which", Mock(return_value="/bin/codex"))
    register = Mock()
    handler = Mock()
    bolt = Mock()
    monkeypatch.setattr(app, "register_listener", register)
    monkeypatch.setattr(app, "SocketModeHandler", handler)
    monkeypatch.setattr(app, "App", Mock(return_value=bolt))

    app.main()

    register.assert_called_once_with(
        bolt,
        team_id="TTEAM",
        channel_id="CCHANNEL",
        user_id="UOWNER",
        allowed_bots={JARVIS_BOT_ID: JARVIS_USER_ID},
        runtime=CodexAdapter(
            executable="/bin/codex",
            workspace=workspace.resolve(),
            bridge_dir=repo,
            schema_path=app.TASK_RESULT_SCHEMA,
            domains={"example.com": "allow"},
        ),
        event_store=repo / "slack-events.db",
        workspace=workspace.resolve(),
    )
    handler.assert_called_once_with(bolt, "example-app-token")
    handler.return_value.start.assert_called_once_with()


@pytest.mark.parametrize("host", ["*", "*.example.com", "localhost", "127.0.0.1", "https://example.com"])
def test_network_allowlist_rejects_broad_or_non_dns_destinations(host):
    with pytest.raises(ValueError, match="exact DNS"):
        codex_adapter.network_domains(host)


def test_empty_network_allowlist_disables_egress(codex_runtime, mock_runtime):
    popen, _, _ = mock_runtime(output=json.dumps(SUCCESS))
    assert codex_runtime().run(REQUEST, on_start=Mock()).output == SUCCESS
    assert "permissions.slack-workspace.network.enabled=false" in popen.call_args.args[0]


def test_main_rejects_repo_parent_as_workspace(tmp_path, monkeypatch):
    repo = tmp_path / "bot"
    repo.mkdir()
    monkeypatch.setattr(app, "BRIDGE_DIR", repo)
    monkeypatch.setenv("CODEX_WORKSPACE", str(tmp_path))
    with pytest.raises(SystemExit, match="dedicated directory"):
        app.main()
