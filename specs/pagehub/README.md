# specs/pagehub — PageHub pre-promote eval gate

Four `FixtureBundle` collections (same schema as `fixtures/`). A PageHub
staging release must pass all of them (100%, see `manifest.json`) before it
is promoted to preprod. Routes come from PageHub's public `/openapi.json`
(staging, 2026-12-16). Only the unauthenticated `/health`, `/` and 401
guards have been checked against the live system so far.

Set these per run:
- `BASE_URL`: staging (the default) or the preprod URL.
- `APP_ID` / `APP_SLUG`: the eval account's seeded app.
- `FOREIGN_APP_ID`: another tenant's app, used only by auth-health.
- secret `PAGEHUB_TOKEN`: the eval account's token. The secret is keys-only
  in the files.

`api/tests/test_pagehub_specs.py` validates the files.
