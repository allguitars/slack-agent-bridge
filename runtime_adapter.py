from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True)
class RuntimeResult:
    runtime_status: str
    exit_code: int | None
    elapsed: float
    output: object = None
    detail: str | None = None


class RuntimeAdapter(Protocol):
    def run(self, prompt: str, *, on_start: Callable[[], None]) -> RuntimeResult: ...
