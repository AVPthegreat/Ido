import time
from dataclasses import dataclass, field


@dataclass
class StepTimer:
    name: str
    total_time: float = 0.0
    calls: int = 0
    started: float = field(default=0.0, repr=False)

    def __enter__(self) -> "StepTimer":
        self.started = time.perf_counter()
        return self

    def __exit__(self, *exc: object) -> None:
        self.total_time += time.perf_counter() - self.started
        self.calls += 1

    def mean(self) -> float:
        return self.total_time / max(self.calls, 1)
