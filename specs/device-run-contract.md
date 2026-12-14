# Open DeviceRun HTTP Contract & Async `poll_until`

**Status:** Implemented (`CAPABILITIES`: `poll_until`, `device_run_contract`).

## Motivation

`pagehub-evals` is a pure, vendor-neutral evaluation engine (Apache-2.0): it
never embeds cloud SDKs, AWS credentials, or vendor-specific mobile drivers.
Real mobile Device Farm runs (AWS Device Farm, BrowserStack, local
Appium/emulators, Maestro Cloud) take 5-20 minutes and are bridged over HTTP —
the same decoupled pattern used by
[pagehub-browser](https://github.com/pagehub-io/pagehub-browser).

This specification defines two composable primitives:

1. **Async `poll_until`** on any request step in `pagehub-evals` so long-running
   external jobs complete cleanly without hitting per-request HTTP timeouts.
2. **Open `DeviceRun` HTTP Contract** (`POST /v1/device-runs` ->
   `GET /v1/device-runs/{id}`) so any mobile Device Farm bridge is immediately
   gradable with existing `json_path_*` assertions and rendered in the operator
   triage UI.

---

## 1. Async `poll_until` Step Configuration

Any request (`POST /v1/requests` or `FixtureRequest`) accepts an optional
`poll_until` object:

```json
{
  "path": "$.status",
  "terminal_values": ["passed", "failed", "errored", "stopped", "cancelled"],
  "timeout_ms": 1200000,
  "interval_ms": 5000,
  "max_interval_ms": 30000,
  "backoff_factor": 1.5,
  "max_polls": 200
}
```

### Terminal-State Predicates

Exactly one predicate mode is required:

| Field | Stops polling when |
|---|---|
| `terminal_values: list[scalar]` | `path` resolves to one of the listed scalars (strict bool vs int) |
| `pending_values: list[scalar]` | `path` resolves and its value is NOT in the listed scalars |
| `exists: true` | `path` resolves to any non-null value |

### Timing & Backoff Bounds

| Field | Default | Bounds | Notes |
|---|---|---|---|
| `timeout_ms` | `1200000` (20m) | `100`..`3600000` | Total wall-clock budget for this step |
| `interval_ms` | `5000` (5s) | `10`..`300000` | Delay after poll 1 |
| `max_interval_ms` | `max(interval_ms, 30000)` | `10`..`300000` | Cap for exponential backoff (`>= interval_ms`) |
| `backoff_factor` | `1.5` | `1.0`..`10.0` | Multiplier per poll: `min(max_interval_ms, interval_ms * factor^(n-1))` |
| `max_polls` | `null` (unlimited) | `1`..`2000` | Optional hard cap on successful 2xx polls |

### Execution Semantics

- Each individual HTTP poll uses the request's own `timeout_ms` (default 10s,
  max 60s) with the engine's per-attempt ceiling (`timeout_s + 10s`).
- Transient transport errors or `429`/`502`/`503`/`504` statuses are retried
  up to `_TRANSIENT_MAX_ATTEMPTS` (4) consecutive times before aborting the
  step. Any non-transient response resets the consecutive counter.
- Non-2xx non-transient statuses (e.g., `401`, `404`, `500`) stop polling
  immediately and run the step's evaluations against that response.
- Reaching `timeout_ms`, `max_polls`, or `RUN_BUDGET_SECONDS` without a
  terminal state sets `transport_error` (`poll_until timeout: ...`) so the step
  never vacuously passes while preserving the last `response_body_excerpt`.
- Once a terminal state is reached, the final response is graded with the
  step's normal `evaluations[]` and feeds `capture` rules.
- Evidence records `poll: {polls, elapsed_ms, terminal_reached, timed_out, last_value}`
  (with `last_value` redacted and bounded).

---

## 2. Open `DeviceRun` HTTP Bridge Contract

A compliant Device Farm driver runs as an external HTTP service pointed at via
an environment variable (for example `{{DEVICE_FARM_URL}}`).

### `POST /v1/device-runs`

Schedules a device run and returns `201 Created` (or `202 Accepted`) with a
`DeviceRunResponse`.

Request body (`CreateDeviceRunRequest`):

```json
{
  "platform": "ios",
  "app_version": "1.4.2+98",
  "app_ref": "s3://builds/app-1.4.2.ipa",
  "suite_ref": "s3://builds/suite-smoke.zip",
  "device_pool": "top-ios-devices",
  "timeout_minutes": 20,
  "metadata": {
    "run_id": "{{RUN_ID}}"
  }
}
```

### `GET /v1/device-runs/{id}`

Returns `200 OK` with `DeviceRunResponse` (or `404` if unknown):

```json
{
  "id": "dr-01J...",
  "status": "passed",
  "platform": "ios",
  "app_version": "1.4.2+98",
  "checks": [
    {
      "name": "cold-launch",
      "status": "passed",
      "duration_ms": 1820,
      "message": null,
      "device": "iPhone 15 Pro"
    }
  ],
  "crashes": [],
  "metered_minutes": 4.2,
  "artifact_urls": [
    "https://artifacts.example.test/runs/dr-01J/video.mp4"
  ],
  "provider": "aws-device-farm",
  "device_pool": "top-ios-devices",
  "started_at": "2026-12-14T20:00:00Z",
  "finished_at": "2026-12-14T20:04:12Z",
  "error": null
}
```

### Status Lifecycle

- Non-terminal: `queued`, `running`
- Terminal: `passed`, `failed`, `errored`, `stopped`, `cancelled`

### `DELETE /v1/device-runs/{id}` (optional)

Requests cancellation of an in-flight run and returns `200 OK` with the updated
`DeviceRunResponse`.

### Grading with Existing `json_path_*` Assertions

No special DeviceRun evaluator kind is needed:

- `json_path_eq`: `$.status == "passed"`
- `json_path_not_exists`: `$.crashes[0]` (zero crashes)
- `json_path_not_exists`: `$.checks[?(@.status=='failed')]` (no failed checks)
- `json_path_eq`: `$.checks[?(@.name=='cold-launch')].status == "passed"`
- `json_path_cmp`: `$.metered_minutes <= 20`
- `json_path_exists`: `$.artifact_urls[0]`

### Operator UI Visibility

The `mobile/` run detail screen automatically detects any step whose
`response_body_excerpt` conforms to the `DeviceRunResponse` contract and
renders a dedicated `DeviceRunCard` showing platform, app version, status,
per-check outcomes, crash records, metered minutes, and clickable `http(s)`
artifact links alongside `poll_until` telemetry.

---

## 3. Reference Driver

See [`drivers/aws-device-farm/README.md`](../drivers/aws-device-farm/README.md)
for the Apache-2.0 reference driver bridging this contract to AWS Device Farm
directly or via an IAM-fenced gatekeeper Lambda.
