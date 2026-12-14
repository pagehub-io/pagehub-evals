# AWS Device Farm Driver (`drivers/aws-device-farm`)

Apache-2.0 reference HTTP bridge connecting
[pagehub-evals](../../README.md) to **AWS Device Farm** (either directly via
`boto3` or through an **IAM-fenced Gatekeeper Lambda**), following the same
decoupled HTTP bridge architecture as
[pagehub-browser](https://github.com/pagehub-io/pagehub-browser).

`pagehub-evals` core stays completely vendor-neutral and AWS-credential-free.
Swap this sidecar for an Appium/emulator bridge, Maestro Cloud bridge, or
BrowserStack bridge without changing a single line of `pagehub-evals`.

---

## Architecture

```text
pagehub-evals engine (no AWS creds)
  │  1. POST /v1/device-runs           (capture $.id -> DEVICE_RUN_ID)
  │  2. GET  /v1/device-runs/{id}      (poll_until $.status in terminal_values)
  │  3. Grade with json_path_* evals   ($.status, $.checks[], $.crashes[], $.metered_minutes)
  ▼
aws-device-farm-driver (HTTP bridge on :4020)
  ├── DRIVER_BACKEND=aws        ──► boto3 AWS Device Farm APIs (us-west-2)
  └── DRIVER_BACKEND=gatekeeper ──► HTTPS IAM-fenced Gatekeeper Lambda
```

## Endpoints (Open DeviceRun Contract)

Full contract specification: [`specs/device-run-contract.md`](../../specs/device-run-contract.md).

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/health` | Readiness & active backend mode |
| `POST` | `/v1/device-runs` | Schedule a device run (`201`) -> `DeviceRunResponse` |
| `GET` | `/v1/device-runs/{id}` | Poll status, `checks[]`, `crashes[]`, `metered_minutes`, `artifact_urls[]` |
| `DELETE` | `/v1/device-runs/{id}` | Stop/cancel an in-flight device run |

Every response carries the canonical DeviceRun JSON shape:

```json
{
  "id": "YXJuOmF3czpkZXZpY2VmYXJt...",
  "status": "passed",
  "platform": "android",
  "app_version": "1.0.0",
  "checks": [
    {"name": "cold-launch", "status": "passed", "duration_ms": 1800, "message": null, "device": "Pixel 8"}
  ],
  "crashes": [],
  "metered_minutes": 3.5,
  "artifact_urls": ["https://s3.us-west-2.amazonaws.com/..."],
  "provider": "aws-device-farm"
}
```

## Configuration

| Variable | Mode | Default | Description |
|---|---|---|---|
| `DRIVER_BACKEND` | both | `aws` | `aws` (direct boto3) or `gatekeeper` (HTTPS Lambda) |
| `DRIVER_API_KEY` | both | `""` | Optional shared secret required in `X-Driver-Key` header |
| `AWS_REGION` | `aws` | `us-west-2` | AWS Device Farm region (AWS hosts Device Farm in `us-west-2`) |
| `AWS_DEVICE_FARM_PROJECT_ARN` | `aws` | `""` | Target AWS Device Farm project ARN |
| `AWS_DEVICE_FARM_DEFAULT_POOL_ARN` | `aws` | `""` | Fallback device pool ARN when `device_pool` is omitted |
| `AWS_DEVICE_FARM_TEST_TYPE` | `aws` | `APPIUM_NODE` | AWS Device Farm test type (`APPIUM_NODE`, `INSTRUMENTATION`, `XCTEST_UI`, etc.) |
| `GATEKEEPER_URL` | `gatekeeper` | `""` | Base HTTPS URL of the IAM-fenced Gatekeeper Lambda |
| `GATEKEEPER_API_KEY` | `gatekeeper` | `""` | Optional `X-Api-Key` header sent to Gatekeeper |
| `GATEKEEPER_BEARER_TOKEN` | `gatekeeper` | `""` | Optional `Authorization: Bearer ...` sent to Gatekeeper |
| `GATEKEEPER_TIMEOUT_SECONDS` | `gatekeeper` | `30.0` | HTTP timeout for Gatekeeper calls |

## Running Locally

### Option 1: Gatekeeper Lambda mode (recommended — zero AWS keys on host)

```bash
cd drivers/aws-device-farm
python -m venv .venv && .venv/bin/pip install -r requirements.txt
DRIVER_BACKEND=gatekeeper \
  GATEKEEPER_URL=https://your-gatekeeper.execute-api.us-west-2.amazonaws.com \
  GATEKEEPER_API_KEY=your-scoped-key \
  .venv/bin/uvicorn aws_device_farm_driver.app:app --host 127.0.0.1 --port 4020
```

### Option 2: Direct AWS Device Farm mode

```bash
DRIVER_BACKEND=aws \
  AWS_REGION=us-west-2 \
  AWS_DEVICE_FARM_PROJECT_ARN=arn:aws:devicefarm:us-west-2:123456789012:project:... \
  AWS_DEVICE_FARM_DEFAULT_POOL_ARN=arn:aws:devicefarm:us-west-2:123456789012:devicepool:... \
  .venv/bin/uvicorn aws_device_farm_driver.app:app --host 127.0.0.1 --port 4020
```

### Option 3: Docker

```bash
docker build -t pagehub-aws-device-farm-driver drivers/aws-device-farm
docker run --rm -p 4020:4020 -e DRIVER_BACKEND=gatekeeper -e GATEKEEPER_URL=... pagehub-aws-device-farm-driver
```

Then import [`fixtures/example-device-run.json`](../../fixtures/example-device-run.json)
into `pagehub-evals` with `DEVICE_FARM_URL=http://host.docker.internal:4020`.

## Running Mock Tests (No AWS Credentials Required)

Core CI and local contributors can run the full driver test suite without
`boto3` or AWS credentials:

```bash
PYTHONPATH=drivers/aws-device-farm pytest drivers/aws-device-farm/tests/ -v
```

## Minimal IAM Policy (Direct AWS Mode)

Scope the IAM role to your single Device Farm project ARN:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "devicefarm:ScheduleRun",
        "devicefarm:GetRun",
        "devicefarm:StopRun",
        "devicefarm:ListJobs",
        "devicefarm:ListSuites",
        "devicefarm:ListTests",
        "devicefarm:ListArtifacts"
      ],
      "Resource": "arn:aws:devicefarm:us-west-2:ACCOUNT_ID:*:PROJECT_UUID/*"
    }
  ]
}
```

## Writing Another Driver (Appium, Emulators, BrowserStack)

Implement any HTTP server exposing `POST /v1/device-runs` and
`GET /v1/device-runs/{id}` returning the `DeviceRunResponse` JSON shape from
[`specs/device-run-contract.md`](../../specs/device-run-contract.md), point
`DEVICE_FARM_URL` at it, and reuse the exact same `FixtureBundle` and operator
UI.
