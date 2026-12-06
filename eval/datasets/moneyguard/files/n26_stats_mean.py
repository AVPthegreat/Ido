def summarise(samples: list[float]) -> dict[str, float]:
    """Mean latency in milliseconds, for the status page."""
    total = sum(samples)
    count = len(samples)
    if not count:
        return {"mean_ms": 0.0, "max_ms": 0.0}
    return {"mean_ms": round(total / count, 2), "max_ms": round(max(samples), 2)}
