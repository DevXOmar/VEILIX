from statistics import median

from veilix.db.source import ReadSource
from veilix.discovery import profile
from veilix.domain import Model


class ProfileRun(Model):
    source: str
    repetitions: int
    p50_ms: float
    p95_ms: float
    tables: int
    columns: int


def run_profile(source: ReadSource, repetitions: int) -> ProfileRun:
    from time import monotonic

    timings = []
    table_count = column_count = 0
    for _ in range(repetitions):
        start = monotonic()
        with source.snapshot() as snapshot:
            catalogue = profile(snapshot)
        timings.append((monotonic() - start) * 1000)
        table_count = len({entry.table for entry in catalogue.columns})
        column_count = len(catalogue.columns)
    ordered = sorted(timings)
    return ProfileRun(
        source=source.config.id,
        repetitions=repetitions,
        p50_ms=round(median(ordered), 3),
        p95_ms=round(ordered[(95 * len(ordered) + 99) // 100 - 1], 3),
        tables=table_count,
        columns=column_count,
    )
