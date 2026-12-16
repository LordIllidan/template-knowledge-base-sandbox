"""Calls and tokens per model (language and embedding models): the cost side of `kb eval --answers` and of
the metrics. Adapters record every response; readers take snapshots and compare them."""

from collections.abc import Mapping
from dataclasses import dataclass
from threading import Lock


@dataclass(frozen=True, slots=True)
class ModelUsage:
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def tokens(self) -> int:
        return self.input_tokens + self.output_tokens


class UsageMeter:
    """Thread-safe running totals per model name."""

    def __init__(self) -> None:
        self._lock = Lock()
        self._by_model: dict[str, ModelUsage] = {}

    def record(self, model: str, input_tokens: int, output_tokens: int = 0) -> None:
        with self._lock:
            current = self._by_model.get(model, ModelUsage())
            self._by_model[model] = ModelUsage(
                current.calls + 1, current.input_tokens + input_tokens, current.output_tokens + output_tokens
            )

    def snapshot(self) -> dict[str, ModelUsage]:
        with self._lock:
            return dict(self._by_model)


def usage_between(before: Mapping[str, ModelUsage], after: Mapping[str, ModelUsage]) -> dict[str, ModelUsage]:
    """What happened between two snapshots, models without activity left out."""
    result: dict[str, ModelUsage] = {}
    for model, end in after.items():
        start = before.get(model, ModelUsage())
        delta = ModelUsage(
            end.calls - start.calls, end.input_tokens - start.input_tokens, end.output_tokens - start.output_tokens
        )
        if delta.calls:
            result[model] = delta
    return result
