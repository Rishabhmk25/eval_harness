def group_by_hour(timestamps: list[str]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for ts in timestamps:
        bucket = ts[:13]
        counts[bucket] = counts.get(bucket, 0) + 1
    return counts
