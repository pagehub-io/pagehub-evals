# pagehub-evals

Run a sequence of HTTP requests and grade the responses against checks stored
in JSON. A collection defines the order, an environment supplies values such
as the base URL, and a run records the evidence behind the verdict.

For example, [example.json](fixtures/example.json) expects HTTP 200 and a body
containing `httpbin` from the first request. The second request **expects 418**.
That response passes because it matches the check.

## Try it offline

Use Python 3.11 in an activated virtual environment from the repository root.
After installing dependencies, these checks need no account, database or
external HTTP service.

```bash
python -m pip install -r requirements.txt
python -c "from pathlib import Path; from api.fixtures.schemas import FixtureBundle; print(FixtureBundle.model_validate_json(Path('fixtures/example.json').read_bytes()).version)"
python -m pytest -q api/tests/test_runs_engine.py -k verdict
```

The first check prints the fixture version, `1`. The tests exercise the
[run engine](api/runs/engine.py) using synthetic results. A failed assertion
yields `failed`. A transport error, an empty run or a run without evaluations
yields `error`. All passing evaluations yield `passed`.

## Start the HTTP service

Use Docker Compose v2 on an isolated development machine. The supplied
[Compose file](docker-compose.yml) uses public development credentials and
publishes the API on port 8002 and PostgreSQL on 5533. Keep both ports
private. Use a fresh database for experiments.

```bash
docker compose up --build -d
curl http://localhost:8002/health
```

Once the API is ready, open [the interactive API reference](http://localhost:8002/docs).
Compose starts the API and PostgreSQL. Importing fixtures requires a user
token from a compatible authentication service, which runs separately.
The development configuration expects pagehub-auth on host port 8080.

## Run a collection

1. Read the [FixtureBundle v1 guide](fixtures/README.md). A bundle groups
   environments, requests with evaluations, and ordered collections.
   The example targets the public httpbin.org service. For a local test
   double (twin), change `BASE_URL` to a reachable test service before import.
   From Compose, use `host.docker.internal` to reach a server on the host.
2. In the API reference, use a user bearer token and send the bundle as JSON
   to `POST /v1/fixtures/import`. Reimporting replaces the evaluations of
   matching requests. Use unique names to keep experiments separate.
3. Send `POST /v1/runs` with the UUIDs of the imported collection and
   environment as `collection_id` and `environment_id`. Optional `harness_id`
   and `harness_claim` describe the caller and its claim. The engine computes
   the verdict independently.
4. Use the returned run ID with `GET /v1/runs/{run_id}` until the run finishes.
   Inspect each request and its evaluations in the evidence. Stop local
   services with `docker compose down` when finished.

For UI checks, [pagehub-browser](https://github.com/pagehub-io/pagehub-browser)
exposes Chromium actions as HTTP requests. Capture the session ID from
`POST /v1/sessions`, reuse it for the actions and delete the session at the end.

For real mobile Device Farm checks, the [open DeviceRun contract](specs/device-run-contract.md)
follows the same decoupled HTTP bridge pattern (`POST /v1/device-runs` ->
`GET /v1/device-runs/{id}` with async `poll_until` grading). See
[example-device-run.json](fixtures/example-device-run.json) and the reference
[AWS Device Farm driver](drivers/aws-device-farm/README.md).

## Contributing

**Database tests truncate tables.** Set `DATABASE_URL` to a disposable test
database before running `python -m pytest -q api/tests`. Database-backed tests
can skip when PostgreSQL is unreachable. Check the skip summary before
claiming database coverage. Keep tokens, credentials and private response
data out of fixture files.

## License

Licensed under the [Apache License, Version 2.0](LICENSE).
