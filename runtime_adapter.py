from collections.abc import Callable
from dataclasses import dataclass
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


@dataclass(frozen=True)
class RuntimeResult:
    runtime_status: str
    exit_code: int | None
    elapsed: float
    output: object = None
    detail: str | None = None
    command_events: tuple[CommandEvidence, ...] | None = None
    diagnostics: RuntimeDiagnostics | None = None


class RuntimeAdapter(Protocol):
    def run(self, prompt: str, *, on_start: Callable[[], None], collect_evidence: bool = False) -> RuntimeResult: ...
