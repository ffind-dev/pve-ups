"""Configurations from earlier versions must keep meaning exactly the same thing.

The fixtures in tests/compat/ have the shapes earlier releases wrote (2.x single SNMP
block, 3.5 untyped hosts, 4.0 clusters, 4.6 with every source type) plus hand-edited
oddities. Each one is checked against a golden file holding what this code made of it
when the golden file was written — through every path a stored configuration takes:

* loading it from disk (an update starting on an existing config.yaml),
* saving and loading it again (the first save after an update),
* the settings page saving it back unchanged (masked secrets and all),
* exporting a backup and importing it again.

A refactoring of the models must leave all four identical. Regenerate the golden files
ONLY for an intended change of meaning: PVE_USV_REGEN_GOLDEN=1 pytest tests/test_config_compat.py
"""

import json
import os
from pathlib import Path

import pytest

from app import main
from app.config import (
    AppConfig,
    _to_serialisable,
    assign_email_ids,
    assign_host_ids,
    assign_ups_ids,
    assign_webhook_ids,
    load_config,
    migrate_history_default,
    save_config,
)
from app.engine import Engine

COMPAT = Path(__file__).resolve().parent / "compat"
FIXTURES = sorted(p.stem for p in COMPAT.glob("*.yaml"))
REGEN = os.environ.get("PVE_USV_REGEN_GOLDEN") == "1"


def _golden(name: str, data: dict) -> dict:
    path = COMPAT / f"{name}.golden.json"
    if REGEN:
        path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    assert path.exists(), f"golden file missing: {path.name} (see module docstring)"
    return json.loads(path.read_text(encoding="utf-8"))


def _plain(cfg: AppConfig) -> dict:
    # Through JSON once, so the comparison sees exactly what a file would hold.
    return json.loads(json.dumps(_to_serialisable(cfg), sort_keys=True))


def test_there_are_fixtures():
    assert len(FIXTURES) >= 5


@pytest.mark.parametrize("name", FIXTURES)
def test_loading_an_older_config_means_what_it_always_meant(name):
    cfg = load_config(COMPAT / f"{name}.yaml")
    assert _plain(cfg) == _golden(name, _plain(cfg))


@pytest.mark.parametrize("name", FIXTURES)
def test_the_first_save_after_an_update_changes_nothing(name, tmp_path):
    cfg = load_config(COMPAT / f"{name}.yaml")
    path = tmp_path / "config.yaml"
    save_config(cfg, path)
    again = load_config(path)
    assert _plain(again) == _golden(name, _plain(cfg))
    # And a second round trip is a fixed point.
    save_config(again, path)
    assert _plain(load_config(path)) == _plain(again)


@pytest.mark.parametrize("name", FIXTURES)
def test_saving_the_settings_page_unchanged_keeps_every_secret(name):
    """What the browser gets (secrets masked) and posts back unchanged must be a no-op."""
    cfg = load_config(COMPAT / f"{name}.yaml")
    sent_to_browser = json.loads(json.dumps(main._sanitized_config(cfg)))
    merged = main._merge_config(sent_to_browser, cfg)
    assert _plain(merged) == _golden(name, _plain(cfg))


@pytest.mark.parametrize("name", FIXTURES)
def test_a_backup_imports_to_the_same_config(name):
    cfg = load_config(COMPAT / f"{name}.yaml")
    data = json.loads(json.dumps(main._exportable_config(cfg)))
    data["ui_password_hash"] = cfg.ui_password_hash
    data["session_secret"] = cfg.session_secret
    imported = AppConfig.model_validate(migrate_history_default(data))
    assign_ups_ids(imported.ups)
    assign_host_ids(imported.hosts)
    assign_webhook_ids(imported.notifications.webhooks)
    assign_email_ids(imported.notifications.email)
    assert _plain(imported) == _golden(name, _plain(cfg))


@pytest.mark.parametrize("name", FIXTURES)
def test_the_engine_takes_every_older_config(name):
    """Building the engine and its status page must work on each of them."""
    eng = Engine(load_config(COMPAT / f"{name}.yaml"), sandbox=True)
    snap = eng.snapshot()
    assert [h["id"] for h in snap["hosts"]] == [h.key for h in eng.cfg.ordered_hosts()]
