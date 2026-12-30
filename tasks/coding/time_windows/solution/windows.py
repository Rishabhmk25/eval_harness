from datetime import UTC, datetime

def group_by_hour(timestamps: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ts in timestamps:
        dt = datetime.fromisoformat(ts.replace('Z', '+00:00')).astimezone(UTC)
        bucket = dt.strftime('%Y-%m-%dT%H')
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts
