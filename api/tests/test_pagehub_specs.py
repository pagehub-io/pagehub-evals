"""specs/pagehub/: every PageHub pre-promote gate collection is a valid
``FixtureBundle``, is listed in the manifest, targets ``{{BASE_URL}}`` only,
and carries no secret material. Pure parse — no DB, no network."""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from api.fixtures.schemas import FixtureBundle

SPEC_DIR = Path(__file__).resolve().parents[2] / "specs" / "pagehub"
MANIFEST = json.loads((SPEC_DIR / "manifest.json").read_text())
FILES = sorted(p.name for p in SPEC_DIR.glob("pagehub-e2e-*.json"))
EXPECTED = {
    "pagehub-e2e-chat-preview-iterate.json",
    "pagehub-e2e-qc-gates-release.json",
    "pagehub-e2e-nl-support-cards.json",
    "pagehub-e2e-auth-health.json",
}
# Bearer tokens, JWTs, AWS keys, private keys.
SECRET_RE = re.compile(
    r"Bearer (?!\{\{PAGEHUB_TOKEN\}\}|not-a-jwt)|eyJ[A-Za-z0-9_-]{10,}|AKIA[0-9A-Z]{16}|PRIVATE KEY"
)


def _load(name: str) -> tuple[str, FixtureBundle]:
    raw = (SPEC_DIR / name).read_text()
    return raw, FixtureBundle.model_validate(json.loads(raw))


def test_all_four_collections_present_and_in_manifest():
    assert set(FILES) == EXPECTED
    assert {c["file"] for c in MANIFEST["collections"]} == EXPECTED
    assert MANIFEST["pass_threshold"] == 1.0


@pytest.mark.parametrize("name", FILES)
def test_bundle_validates_and_matches_manifest(name):
    _, bundle = _load(name)
    entry = next(c for c in MANIFEST["collections"] if c["file"] == name)
    assert [c.name for c in bundle.collections] == [entry["collection"]]
    req_names = {r.name for r in bundle.requests}
    assert set(bundle.collections[0].items) == req_names
    for art in entry["artifacts"]:
        assert art["request"] in req_names
    for r in bundle.requests:
        assert r.evaluations, f"{r.name} asserts nothing"
        assert any(e.kind.value == "status_eq" for e in r.evaluations) or r.name.endswith(
            ("-apply", "-guarded")
        )


@pytest.mark.parametrize("name", FILES)
def test_base_url_is_parameterized(name):
    _, bundle = _load(name)
    for r in bundle.requests:
        assert r.url.startswith("{{BASE_URL}}/"), r.url
        assert "pagehub" not in r.url.split("}}", 1)[1].split("/")[0]
    (env,) = bundle.environments
    assert env.variables["BASE_URL"] == MANIFEST["base_urls"]["staging"]
    for key in MANIFEST["required_variables"]:
        assert key in env.variables


@pytest.mark.parametrize("name", FILES)
def test_no_hardcoded_secrets(name):
    raw, bundle = _load(name)
    assert not SECRET_RE.search(raw)
    for env in bundle.environments:
        assert set(env.secrets) == set(MANIFEST["required_secrets"])
        assert all(v == "" for v in env.secrets.values())
        assert all(v == "" for k, v in env.variables.items() if k != "BASE_URL")


@pytest.mark.parametrize("name", FILES)
def test_files_are_canonical_sorted_json(name):
    raw = (SPEC_DIR / name).read_text()
    data = json.loads(raw)
    assert raw == json.dumps(data, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
