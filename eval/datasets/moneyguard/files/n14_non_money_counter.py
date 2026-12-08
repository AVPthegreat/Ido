import threading


class HitCounter:
    def __init__(self) -> None:
        self.count = 0
        self.misses = 0
        self._lock = threading.Lock()

    def hit(self) -> None:
        with self._lock:
            self.count += 1

    def miss(self, stats) -> None:
        stats.retries += 1
        self.misses += 1
