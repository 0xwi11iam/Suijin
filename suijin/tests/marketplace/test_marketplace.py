"""The marketplace base: a catalog schema, a loader that validates, honest emptiness.

UPLOADS-BOXES-PLAN phase 6 (WIP): suijin/marketplace/ ships the catalog JSON
schema (skill/plugin entries), a loader that validates every entry, and no
fake entries. The UI destination is the frontend's; this is the contract.
"""

from __future__ import annotations

import json

from suijin import marketplace


def _entry(**over):
    base = {
        "id": "web-recon-kit",
        "kind": "skill",
        "name": "Web recon kit",
        "version": "1.0.0",
        "description": "Recon helpers for a web surface.",
        "author": "suijin",
        "tags": ["recon", "web"],
    }
    base.update(over)
    return base


class TestSchema:
    def test_a_valid_skill_entry_passes(self):
        assert marketplace.validate_entry(_entry()) == []

    def test_a_valid_plugin_entry_passes(self):
        assert marketplace.validate_entry(_entry(id="burp-bridge", kind="plugin", name="Burp bridge")) == []

    def test_an_invalid_entry_names_every_problem(self):
        problems = marketplace.validate_entry({"id": "Bad Id!", "kind": "theme", "name": ""})
        joined = " ".join(problems)
        assert "id" in joined and "kind" in joined and "name" in joined

    def test_an_unknown_kind_is_refused_by_name(self):
        problems = marketplace.validate_entry(_entry(kind="theme"))
        assert any("theme" in p for p in problems)


class TestCatalogLoader:
    def test_the_shipped_catalog_loads_and_is_honestly_empty(self):
        catalog = marketplace.load_catalog()
        assert catalog == {"entries": [], "errors": []} or catalog["entries"] == []
        # WIP with the real empty catalog: no fake entries, ever
        assert all(not e for e in catalog["entries"])

    def test_an_invalid_entry_file_is_reported_not_dropped_silently(self, tmp_path):
        bad = tmp_path / "catalog.json"
        bad.write_text(json.dumps({"entries": [_entry(), {"id": "x", "kind": "nope", "name": ""}]}))
        catalog = marketplace.load_catalog(bad)
        assert len(catalog["entries"]) == 1  # the good one still loads
        assert len(catalog["errors"]) == 1 and "x" in catalog["errors"][0]

    def test_a_torn_catalog_file_is_an_error_sentence(self, tmp_path):
        torn = tmp_path / "catalog.json"
        torn.write_text("{not json")
        catalog = marketplace.load_catalog(torn)
        assert catalog["entries"] == [] and catalog["errors"]

    def test_a_missing_catalog_is_empty_not_an_error(self, tmp_path):
        catalog = marketplace.load_catalog(tmp_path / "nope.json")
        assert catalog == {"entries": [], "errors": []}

    def test_the_schema_itself_is_a_real_json_schema(self):
        schema = marketplace.schema()
        assert schema["type"] == "object"
        assert "entries" in schema["properties"]
        item = schema["properties"]["entries"]["items"]
        assert set(item["required"]) <= {"id", "kind", "name", "version", "description"}
        assert set(item["properties"]["kind"]["enum"]) == {"skill", "plugin"}

    def test_entries_are_deduped_by_id_newest_version_wins(self, tmp_path):
        path = tmp_path / "catalog.json"
        path.write_text(json.dumps({"entries": [
            _entry(version="1.0.0"), _entry(version="2.0.0"),
        ]}))
        catalog = marketplace.load_catalog(path)
        assert len(catalog["entries"]) == 1 and catalog["entries"][0]["version"] == "2.0.0"
        assert catalog["errors"] == []
