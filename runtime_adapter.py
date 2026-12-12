"""Define the execution interface and result types shared by coding agents.

Adapters call on_start when the process starts and return a RuntimeResult
with process status, elapsed time, unvalidated output, and available
diagnostics. The bridge validates the task result."""

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol


@dataclass(frozen=True)
class CommandEvidence:
    command: str
    status: str
    exit_code: int | None
    aggregated_output: str


@dataclass(frozen=True)
class RuntimeDiagnostics:
    stderr: str | None
    first_jsonl_error: str | None
    structured_output: str


@dataclass
class EventDiagnostics:
    parse_status: str = "empty"
    lines_read: int = 0
    command_items_seen: int = 0
    truncated: bool = False
    events: list[dict[str, object]] = field(default_factory=list)
    command_pair: str | None = None


@dataclass(frozen=True)
class RuntimeResult:
    runtime_status: str
    exit_code: int | None
    elapsed: float
    output: object = None
    detail: str | None = None
    command_events: tuple[CommandEvidence, ...] | None = None
    diagnostics: RuntimeDiagnostics | None = None
    event_diagnostics: EventDiagnostics | None = None


class RuntimeAdapter(Protocol):
    def run(self, prompt: str, *, on_start: Callable[[], None], collect_evidence: bool = False) -> RuntimeResult: ...
