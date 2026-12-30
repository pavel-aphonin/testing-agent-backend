"""Record only schema-defined dimensions, never client paths or request data."""

from collections import Counter, defaultdict
from functools import lru_cache
from math import ceil

from sqlalchemy import text
from starlette.routing import compile_path

WEB_MEASURES = frozenset(
    {
        "LCP",
        "INP",
        "CLS",
        "FCP",
        "TTFB",
        "ready",
        "long_task",
        "ws_connect_ms",
        "ws_duration_ms",
        "api_ms",
        "login_ms",
        "run_submit_ms",
    }
)


@lru_cache(maxsize=1)
def _routes(app):
    from fastapi import routing

    # New FastAPI versions keep included routers nested. On older versions
    # the top-level list already contains the complete path templates.
    routes = getattr(routing, "iter_route_contexts", iter)(app.routes)
    by_endpoint = defaultdict(list)
    for route in routes:
        path = getattr(route, "path", None)
        if path and getattr(route, "methods", None):
            by_endpoint[route.endpoint].append((path, compile_path(path)[0]))
    return by_endpoint


def route_label(request):
    method = request.method
    if method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD"}:
        return None
    endpoint = request.scope.get("endpoint")
    for template, regex in _routes(request.app).get(endpoint, ()):
        if regex.fullmatch(request.scope["path"]):
            # Exclude instrumentation, health probes and static documentation.
            if template.startswith(("/api/telemetry/", "/docs", "/redoc", "/openapi", "/health")):
                return None
            return f"{method} {template}"
    return f"{method} (unmatched)"


def upper(value):
    # Two significant decimal places. Zero is a valid CLS observation.
    step = 10 ** max(0, len(str(value)) - 2)
    return ((value + step - 1) // step) * step


def rows_for(day, source, samples):
    grouped = {}
    for metric, status, sample in samples:
        value = max(0, round(sample))
        key = (metric, status, upper(value))
        n, peak = grouped.get(key, (0, 0))
        grouped[key] = n + 1, max(peak, value)
    return [
        {
            "day": day,
            "source": source,
            "metric": m,
            "status": status,
            "bucket": bucket,
            "total": total,
            "peak": peak,
        }
        for (m, status, bucket), (total, peak) in sorted(grouped.items())
    ]


INSERT = text("""
    INSERT INTO performance_counts (day, source, metric, status, bucket, total, peak)
    VALUES (:day, :source, :metric, :status, :bucket, :total, :peak)
    ON CONFLICT (day, source, metric, status, bucket) DO UPDATE
    SET total = performance_counts.total + EXCLUDED.total,
        peak = greatest(performance_counts.peak, EXCLUDED.peak)
""")


def summarize(records):
    metrics = defaultdict(Counter)
    statuses = defaultdict(Counter)
    peaks = Counter()
    for r in records:
        key = (r.source, r.metric)
        metrics[key][r.bucket] += r.total
        statuses[key][r.status] += r.total
        peaks[key] = max(peaks[key], r.peak)
    output = []
    for key, histogram in sorted(metrics.items()):
        total = sum(histogram.values())
        count = 0
        percentiles = {}
        for bucket, n in sorted(histogram.items()):
            count += n
            for q in (50, 75, 95, 99):
                if count >= ceil(total * q / 100):
                    percentiles.setdefault(f"p{q}", min(bucket, peaks[key]))
        output.append(
            {
                "source": key[0],
                "metric": key[1],
                "total": total,
                "max": peaks[key],
                "statuses": dict(statuses[key]),
                **percentiles,
            }
        )
    return output


async def report(session, start):
    rows = await session.execute(
        text("""
        SELECT source, metric, status, bucket, SUM(total)::bigint AS total, MAX(peak) AS peak
        FROM performance_counts WHERE day >= :start GROUP BY source, metric, status, bucket
    """),
        {"start": start},
    )
    return summarize(rows)
