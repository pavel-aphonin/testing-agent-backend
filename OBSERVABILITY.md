# Markov telemetry

Enable PRODUCT_ANALYTICS_ENABLED=true on the API and VITE_PRODUCT_ANALYTICS_ENABLED=true
at web build time. Both default off. The database migration creates product_counts.
The system administrator can read /settings?tab=metrics or GET /api/telemetry/summary?days=7
with the normal session. The allowed window is 1–90 UTC calendar days including today.

Each row is a daily total for a source, event, outcome and server latency bucket.
There are no visitor IDs, event payloads or cross-request joins. The window limits
the report, not retention. Client names are defined by WEB_EVENTS in app/api/product.py.
Client reports are best effort, untrusted, affected by blockers, Do Not Track and
Global Privacy Control. Do not use them for billing or unique-user conversion.
The batch endpoint requires a listed CORS origin, up to 12 names, 512 bytes and
240 batches per minute per process. Send only text/plain, no credentials.

The API maps a fixed list of routes in app/observability/product.py to request counts.
A successful login request means a token was issued. The separate web sign-in success
includes profile loading. A successful run creation can still be followed by an agent
wake failure. Run status changes are counted after the worker or cancellation commit.
The counters are best effort. Latency measures API time until response headers in ms.
Bucket upper bounds are exclusive at 250, 1000, 3000, 8000 and 15000. The final bucket
includes 15000 ms and above. State changes have no latency. Server counts continue
when the client opts out of browser analytics.

## Sentry

Use separate projects. Set SENTRY_DSN on the API and VITE_SENTRY_DSN (public browser
DSN only) on the web build. Set SENTRY_ENVIRONMENT and VITE_SENTRY_ENVIRONMENT to
override deployment defaults. Releases default to markov-api@VERSION and
markov-web@VERSION. Do not put auth tokens or secret DSNs into VITE variables.

Without a DSN each SDK stays disabled. Verify with a synthetic exception in a test
environment. Inspect the delivered exception type, release and source positions,
and verify that test data from the message, URL, credentials and attachment is absent.
Replays, raw logs and profiling are off. Leave SENTRY_TRACES_SAMPLE_RATE at zero
unless the trace payload and quota have been separately reviewed.

## Performance

The system administrator report includes daily API traffic and status counts and
the performance_counts distribution. Only registered route templates are labels.
Unmatched HTTP requests share a fixed label. Health checks, documentation,
the collector, OPTIONS, and WebSockets are outside the API measurements.
API timings stop when response headers become available in the application.
The browser times the Axios client independently. Never subtract their percentiles.

The maximum is measured in whole milliseconds. CLS is stored in thousandths.
Percentiles use the nearest rank and the upper edge of a two-significant-digit
bucket capped at the maximum. The primary distributions are computed across
the entire selected interval, never as averages of daily percentiles.
Browser Web Vitals depend on browser support, visibility and interactions.
Only completed batches contribute. A missing measurement is not a zero.

To verify a production activation set SENTRY_VERIFY_RELEASE to the exact new
API version before deployment. Only the seeding instance attempts the check.
Remove the variable after verification. It has no effect on later releases.
