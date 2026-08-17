from app.domain.schemas import Bar


def resample_bars(bars: list[Bar], minutes: int) -> list[Bar]:
    """Aggregate chronological bars without introducing any future information.

    Buckets are anchored to the first visible bar (normally the regular-session open),
    so a 60-minute replay bar represents 09:30-10:29 rather than an arbitrary wall-clock hour.
    The aggregate timestamp is the timestamp of the last source bar currently visible.
    """
    if minutes <= 1 or len(bars) <= 1:
        return list(bars)
    ordered = sorted(bars, key=lambda item: item.timestamp)
    anchor = ordered[0].timestamp
    buckets: dict[int, list[Bar]] = {}
    for bar in ordered:
        bucket = int((bar.timestamp - anchor).total_seconds() // (minutes * 60))
        buckets.setdefault(bucket, []).append(bar)
    aggregated: list[Bar] = []
    for bucket in sorted(buckets):
        items = buckets[bucket]
        aggregated.append(
            Bar(
                symbol=items[0].symbol,
                timestamp=items[-1].timestamp,
                open=items[0].open,
                high=max(item.high for item in items),
                low=min(item.low for item in items),
                close=items[-1].close,
                volume=sum(item.volume for item in items),
            )
        )
    return aggregated
