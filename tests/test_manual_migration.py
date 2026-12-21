"""Tests for the manual-block default and config-entry migration."""

from __future__ import annotations

import ast
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from custom_components.asc_lite import _async_register_services, async_migrate_entry
from custom_components.asc_lite.const import (
    CONF_MANUAL_BLOCK_SECONDS,
    DEFAULT_MANUAL_BLOCK_SECONDS,
    DOMAIN,
)
from custom_components.asc_lite.coordinator import ASCLiteCoordinator
from custom_components.asc_lite.models import build_runtime_config
from standalone_asc_lite_test import build_entry_from_env


@dataclass
class FakeEntry:
    data: dict[str, Any]
    options: dict[str, Any] = field(default_factory=dict)
    version: int = 1
    title: str = "ASC Lite"
    entry_id: str = "entry-1"


class FakeConfigEntries:
    def __init__(self) -> None:
        self.updates: list[dict[str, Any]] = []

    def async_update_entry(self, entry: FakeEntry, **changes: Any) -> None:
        self.updates.append(changes)
        for key, value in changes.items():
            setattr(entry, key, value)


class FakeServices:
    def __init__(self) -> None:
        self.handlers: dict[tuple[str, str], Any] = {}

    def async_register(self, domain: str, service: str, handler: Any) -> None:
        self.handlers[(domain, service)] = handler


class FakeHass:
    def __init__(self) -> None:
        self.config_entries = FakeConfigEntries()
        self.services = FakeServices()
        self.data: dict[str, Any] = {DOMAIN: {}}


def _base_data() -> dict[str, Any]:
    return {
        "sun_entity_id": "sun.sun",
        "presence_entity_id": "binary_sensor.home",
        "auto_enabled_entity_id": "input_boolean.auto",
        "party_mode_entity_id": "input_boolean.party",
        "covers": [{
            "cover_entity_id": "cover.example",
            "scale": 100,
            "azimuth_min": 120,
            "azimuth_max": 260,
            "elevation_min": 10,
            "elevation_max": 65,
            "lux_enter": 400,
            "lux_exit": 300,
        }],
    }


@pytest.mark.parametrize(
    ("data_value", "options_value", "expected_data", "expected_options", "effective"),
    [
        (3600, None, 10800, None, 10800),
        (3600.0, None, 10800, None, 10800),
        (7200, None, 7200, None, 7200),
        (None, None, None, None, 10800),
        (None, 3600, None, 10800, 10800),
        (7200, 3600, 7200, 10800, 10800),
        (3600, 3600, 3600, 10800, 10800),
        (3600, 7200, 3600, 7200, 7200),
        (None, 7200, None, 7200, 7200),
    ],
)
def test_migration_respects_effective_value_and_other_settings(
    asyncio_run: Any,
    data_value: int | float | None,
    options_value: int | None,
    expected_data: int | None,
    expected_options: int | None,
    effective: int,
) -> None:
    data = _base_data()
    options = {"unrelated_option": "keep"}
    if data_value is not None:
        data[CONF_MANUAL_BLOCK_SECONDS] = data_value
    if options_value is not None:
        options[CONF_MANUAL_BLOCK_SECONDS] = options_value
    entry = FakeEntry(data, options)
    hass = FakeHass()

    assert asyncio_run(async_migrate_entry(hass, entry)) is True

    assert entry.version == 2
    assert entry.data.get(CONF_MANUAL_BLOCK_SECONDS) == expected_data
    assert entry.options.get(CONF_MANUAL_BLOCK_SECONDS) == expected_options
    assert (CONF_MANUAL_BLOCK_SECONDS in entry.data) == (expected_data is not None)
    assert (CONF_MANUAL_BLOCK_SECONDS in entry.options) == (expected_options is not None)
    assert entry.data["covers"] == _base_data()["covers"]
    assert entry.options["unrelated_option"] == "keep"
    assert build_runtime_config(entry).manual_block_seconds == effective
    assert len(hass.config_entries.updates) == 1
    assert hass.config_entries.updates[0]["version"] == 2


@pytest.mark.parametrize("layer", ["data", "options"])
def test_later_user_choice_of_3600_is_not_remigrated(asyncio_run: Any, layer: str) -> None:
    entry = FakeEntry(_base_data())
    entry.data[CONF_MANUAL_BLOCK_SECONDS] = 3600
    hass = FakeHass()
    assert asyncio_run(async_migrate_entry(hass, entry)) is True

    getattr(entry, layer)[CONF_MANUAL_BLOCK_SECONDS] = 3600
    # A new manager represents loading the persisted version after a restart.
    restarted_hass = FakeHass()
    assert asyncio_run(async_migrate_entry(restarted_hass, entry)) is True
    assert restarted_hass.config_entries.updates == []
    assert build_runtime_config(entry).manual_block_seconds == 3600


def test_future_version_is_not_downgraded(asyncio_run: Any) -> None:
    entry = FakeEntry({CONF_MANUAL_BLOCK_SECONDS: 3600}, version=3)
    hass = FakeHass()

    assert asyncio_run(async_migrate_entry(hass, entry)) is False
    assert entry.version == 3
    assert entry.data[CONF_MANUAL_BLOCK_SECONDS] == 3600
    assert hass.config_entries.updates == []


def test_default_and_standalone_environment(monkeypatch: Any) -> None:
    monkeypatch.delenv("ASC_MANUAL_BLOCK_SECONDS", raising=False)
    assert DEFAULT_MANUAL_BLOCK_SECONDS == 10800
    assert build_runtime_config(FakeEntry(_base_data())).manual_block_seconds == 10800
    assert build_entry_from_env().data[CONF_MANUAL_BLOCK_SECONDS] == 10800

    monkeypatch.setenv("ASC_MANUAL_BLOCK_SECONDS", "3600")
    assert build_entry_from_env().data[CONF_MANUAL_BLOCK_SECONDS] == 3600


def test_config_flow_version_and_service_description() -> None:
    integration_dir = Path(__file__).resolve().parents[1] / "custom_components" / "asc_lite"
    tree = ast.parse((integration_dir / "config_flow.py").read_text(encoding="utf-8"))
    flow = next(node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "ASCLiteConfigFlow")
    version = next(
        node.value
        for node in flow.body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "VERSION" for target in node.targets)
    )
    assert isinstance(version, ast.Constant) and version.value == 2

    services = (integration_dir / "services.yaml").read_text(encoding="utf-8")
    duration = services.split("    duration:\n", 1)[1].split("    reason:\n", 1)[0]
    assert "example: 10800" in duration
    assert "default:" not in duration


@pytest.mark.parametrize(("duration", "expected"), [(None, 7200), (1200, 1200)])
def test_service_duration_uses_config_if_omitted(
    asyncio_run: Any, monkeypatch: Any, duration: int | None, expected: int
) -> None:
    entry = FakeEntry(_base_data(), {CONF_MANUAL_BLOCK_SECONDS: 7200}, version=2)
    hass = FakeHass()
    coordinator = ASCLiteCoordinator(
        hass=hass,
        entry=entry,
        config=build_runtime_config(entry),
        logger=logging.getLogger("asc_lite.test"),
    )
    hass.data[DOMAIN][entry.entry_id] = {"coordinator": coordinator}
    monkeypatch.setattr("custom_components.asc_lite.coordinator.monotonic", lambda: 100.0)
    asyncio_run(_async_register_services(hass))
    payload: dict[str, Any] = {"entity_id": "cover.example"}
    if duration is not None:
        payload["duration"] = duration
    call = type("Call", (), {"data": payload})()

    asyncio_run(hass.services.handlers[(DOMAIN, "set_manual_block")](call))

    assert coordinator.manual_blocks.blocks["cover.example"].expires_at == 100.0 + expected