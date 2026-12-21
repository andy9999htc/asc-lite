"""Event-driven manual override regressions without a Home Assistant installation.

The recorded position-only changes have no user or parent context; they do not
prove when a physical movement started or who initiated it.
"""

from __future__ import annotations

import asyncio
import itertools
import logging
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from custom_components.asc_lite import coordinator as runtime
from custom_components.asc_lite.engine.types import Decision
from custom_components.asc_lite.models import CoverConfig, GlobalConfig, ShadingConfig, ThresholdConfig
from custom_components.asc_lite.sensor import ASCLiteManualBlockSensor


COVER = "cover.wohnzimmer"
OTHER = "cover.kinderzimmer"
UTC = timezone.utc


@dataclass
class Clock:
    seconds: float = 1000.0
    wall: datetime = datetime(2026, 12, 18, 12, tzinfo=UTC)

    def advance(self, seconds: float) -> None:
        self.seconds += seconds
        self.wall += timedelta(seconds=seconds)


@dataclass
class FakeContext:
    id: str | None = None
    user_id: str | None = None
    parent_id: str | None = None


@dataclass
class State:
    state: str
    attributes: dict = field(default_factory=dict)
    context: FakeContext = field(default_factory=FakeContext)


class Bus:
    def __init__(self) -> None:
        self.listeners = {}

    def async_listen(self, event_type, callback):
        self.listeners.setdefault(event_type, []).append(callback)

        def unsubscribe():
            self.listeners[event_type].remove(callback)

        return unsubscribe

    def fire(self, event_type, data, context=None):
        event = SimpleNamespace(data=data, context=context or FakeContext())
        for callback in list(self.listeners.get(event_type, [])):
            callback(event)


class States:
    def __init__(self, values):
        self.values = values

    def get(self, entity_id):
        return self.values.get(entity_id)


class Services:
    def __init__(self, bus):
        self.bus = bus
        self.calls = []
        self.error = None
        self.entered = None
        self.release = None

    async def async_call(self, domain, service, data, blocking=False, context=None):
        self.calls.append((domain, service, dict(data), blocking, context))
        self.bus.fire("call_service", {"domain": domain, "service": service, "service_data": data}, context)
        if self.entered is not None:
            self.entered.set()
            await self.release.wait()
        if self.error is not None:
            raise self.error


def make_cover(entity_id=COVER, *, scale=100, weekend=None, presence_managed=False):
    return CoverConfig(
        entity_id=entity_id, name=entity_id, scale=scale,
        morning_open_weekend_time=weekend, presence_managed=presence_managed,
        shading=ShadingConfig(90, 180, 0, 65, ThresholdConfig(18, 400, 300, True)),
    )


@pytest.fixture
def rig(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(runtime, "monotonic", lambda: clock.seconds)
    monkeypatch.setattr(runtime, "_local_now", lambda: clock.wall)
    context_ids = itertools.count()
    monkeypatch.setattr(runtime, "Context", lambda: FakeContext(id=f"asc-{next(context_ids)}"))
    bus = Bus()
    states = States({
        COVER: State("open", {"current_position": 100}),
        OTHER: State("open", {"current_position": 100}),
        "sun.sun": State("above_horizon", {"next_dawn": "2026-12-19T08:00:00+00:00", "next_dusk": "2026-12-18T17:00:00+00:00"}),
        "input_boolean.auto": State("on"),
        "input_boolean.party": State("off"),
        "input_boolean.presence": State("home"),
    })
    hass = SimpleNamespace(bus=bus, states=states, services=Services(bus))
    config = GlobalConfig("ASC", "sun.sun", "input_boolean.presence", "input_boolean.auto",
                          "input_boolean.party", None, None, None, False, 10800,
                          (make_cover(), make_cover(OTHER)))
    coordinator = runtime.ASCLiteCoordinator(hass, SimpleNamespace(entry_id="test"), config, logging.getLogger("asc.test"))

    def state_change(cover_id, state, position=None, *, context=None, extra=None):
        old = states.get(cover_id)
        attrs = dict(extra or {})
        if position is not None:
            attrs["current_position"] = position
        new = State(state, attrs, context or FakeContext())
        states.values[cover_id] = new
        bus.fire("state_changed", {"entity_id": cover_id, "old_state": old, "new_state": new})

    def service(service_name, entity_ids, *, context=None, **data):
        if entity_ids is not None:
            data["entity_id"] = entity_ids
        bus.fire("call_service", {"domain": "cover", "service": service_name, "service_data": data}, context)

    return SimpleNamespace(clock=clock, bus=bus, states=states, hass=hass, coordinator=coordinator,
                           state_change=state_change, service=service, monkeypatch=monkeypatch)


def select_decision(rig, rule="R-LUX-001", target=20):
    decision = Decision(rule, "TEST_REASON", target)
    rig.monkeypatch.setattr(runtime.ASCLiteCoordinator, "_evaluate_cover", lambda self, snapshot, cover: decision)
    return decision


def evaluate_cover(rig, asyncio_run, cover_id=COVER):
    c = rig.coordinator
    cover = next(item for item in c.config.covers if item.entity_id == cover_id)
    asyncio_run(c._async_evaluate_cover(c._build_snapshot(), cover, trigger="test"))


def start(rig, asyncio_run):
    # Register actual listeners without allowing the initial pass to issue commands.
    rig.states.values["input_boolean.auto"] = State("off")
    asyncio_run(rig.coordinator.async_start())
    rig.states.values["input_boolean.auto"] = State("on")


def test_recorded_position_only_events_restart_block_and_notify(rig, asyncio_run):
    start(rig, asyncio_run)
    updates = []
    rig.coordinator.add_listener(lambda: updates.append(rig.clock.seconds))
    rig.state_change(COVER, "open", 58)
    first = rig.coordinator.manual_blocks.blocks[COVER].expires_at
    assert first == rig.clock.seconds + 10800
    rig.clock.advance(15)
    rig.state_change(COVER, "open", 100)
    assert rig.coordinator.manual_blocks.blocks[COVER].expires_at == first + 15
    assert updates == [1000, 1015]
    assert OTHER not in rig.coordinator.manual_blocks.blocks
    select_decision(rig, "R-PRES-002", 100)
    evaluate_cover(rig, asyncio_run)
    assert rig.coordinator.last_decisions[COVER].reason_code == "MANUAL_BLOCK_ACTIVE"
    assert not rig.hass.services.calls


@pytest.mark.parametrize("delay", [20, 34.3, 59, 60, 61])
def test_delayed_expected_final_position_and_timeout(rig, asyncio_run, caplog, delay):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.clock.advance(delay)
    with caplog.at_level(logging.INFO):
        rig.state_change(COVER, "open", 20)
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds) is (delay >= 60)
    assert COVER not in rig.coordinator._expected_moves
    if delay >= 60:
        assert "expectation expired" in caplog.text


@pytest.mark.parametrize("new_state,position", [("opening", 90), ("open", 58), ("closed", 0)])
def test_unexpected_direction_or_stop_is_external(rig, asyncio_run, new_state, position):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.state_change(COVER, new_state, position)
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_expected_intermediate_then_final_state(rig, asyncio_run):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.state_change(COVER, "closing", 70)
    assert COVER in rig.coordinator._expected_moves
    rig.state_change(COVER, "open", 20)
    assert COVER not in rig.coordinator._expected_moves
    assert not rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_user_context_takes_precedence_over_matching_target(rig, asyncio_run):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.state_change(COVER, "open", 20, context=FakeContext(id="external", user_id="user"))
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_different_context_without_user_is_ambiguous_for_a_matching_target(rig, asyncio_run):
    rig.monkeypatch.setattr(runtime, "Context", lambda: FakeContext(id="asc-context"))
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.state_change(COVER, "open", 20, context=FakeContext(id="other-context"))
    # Integrations can issue new, unrelated state contexts for their own updates.
    assert not rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


@pytest.mark.parametrize("service_name", ["open_cover", "close_cover", "stop_cover", "set_cover_position"])
def test_external_service_calls_trigger_per_cover_block(rig, asyncio_run, service_name):
    start(rig, asyncio_run)
    rig.service(service_name, f"{COVER}, cover.not_managed")
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)
    assert OTHER not in rig.coordinator.manual_blocks.blocks


def test_own_service_context_and_unresolvable_target(rig, asyncio_run):
    rig.monkeypatch.setattr(runtime, "Context", lambda: FakeContext(id="asc-context"))
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    assert rig.hass.services.calls[0][4].id == "asc-context"
    assert not rig.coordinator.manual_blocks.blocks
    rig.service("stop_cover", None, area_id="living_room")
    assert not rig.coordinator.manual_blocks.blocks
    rig.service("stop_cover", [COVER, OTHER], context=FakeContext(id="external"))
    assert set(rig.coordinator.manual_blocks.blocks) == {COVER, OTHER}


@pytest.mark.parametrize("old,new", [
    (None, State("open", {"current_position": 50})),
    (State("unknown"), State("open", {"current_position": 50})),
    (State("open", {"current_position": 50}), State("unavailable")),
    (State("open", {"current_position": 50}), State("open", {"current_position": 50, "battery": 42})),
])
def test_nonmovement_events_do_not_start_timer(rig, asyncio_run, old, new):
    start(rig, asyncio_run)
    rig.bus.fire("state_changed", {"entity_id": COVER, "old_state": old, "new_state": new})
    assert not rig.coordinator.manual_blocks.blocks


def test_stop_unsubscribes_and_clears_transient_state(rig, asyncio_run):
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    asyncio_run(rig.coordinator.async_stop())
    assert all(not callbacks for callbacks in rig.bus.listeners.values())
    assert not rig.coordinator.manual_blocks.blocks
    rig.state_change(COVER, "open", 100)
    assert not rig.coordinator.manual_blocks.blocks


@pytest.mark.parametrize("scale,invert,target,native", [(100, False, 20, 20), (10, False, 20, 2), (100, True, 20, 80), (10, True, 20, 8)])
def test_target_scaling_and_expected_positions_use_service_coordinates(rig, asyncio_run, scale, invert, target, native):
    c = rig.coordinator
    c.config = replace(c.config, invert_positions_global=invert, covers=(make_cover(scale=scale),))
    rig.states.values[COVER] = State("open", {"current_position": scale})
    start(rig, asyncio_run)
    select_decision(rig, target=target)
    evaluate_cover(rig, asyncio_run)
    assert rig.hass.services.calls[0][2]["position"] == native
    rig.state_change(COVER, "open", native)
    assert not c.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_scale_ten_does_not_confuse_adjacent_position_with_target(rig, asyncio_run):
    c = rig.coordinator
    c.config = replace(c.config, covers=(make_cover(scale=10),))
    rig.states.values[COVER] = State("open", {"current_position": 10})
    start(rig, asyncio_run)
    select_decision(rig, target=20)
    evaluate_cover(rig, asyncio_run)
    rig.state_change(COVER, "open", 3)
    assert c.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_same_target_is_not_reissued_while_move_is_expected(rig, asyncio_run):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.clock.advance(31)
    evaluate_cover(rig, asyncio_run)
    assert len(rig.hass.services.calls) == 1
    assert rig.coordinator.last_decisions[COVER].reason_code == "MOVE_IN_PROGRESS"
    rig.clock.advance(29)
    evaluate_cover(rig, asyncio_run)
    assert len(rig.hass.services.calls) == 2


@pytest.mark.parametrize("rule,target", [("R-ASTRO-001", 20), ("R-ASTRO-002", 100)])
def test_accepted_astro_clears_only_affected_timer_even_at_target(rig, asyncio_run, rule, target):
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", target)
    asyncio_run(rig.coordinator.async_set_manual_block(COVER))
    rig.state_change(OTHER, "open", 58)
    select_decision(rig, rule, target)
    evaluate_cover(rig, asyncio_run)
    assert rig.hass.services.calls[0][2]["position"] == target
    assert not rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)
    assert rig.coordinator.manual_blocks.is_active(OTHER, now=rig.clock.seconds)


@pytest.mark.parametrize("outcome", ["failure", "duplicate", "unavailable", "already_today", "party"])
def test_unsuccessful_astro_does_not_clear_manual_block(rig, asyncio_run, outcome):
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    select_decision(rig, "R-PARTY-001" if outcome == "party" else "R-ASTRO-001")
    if outcome == "failure":
        rig.hass.services.error = RuntimeError("rejected")
    elif outcome == "duplicate":
        rig.coordinator.tracker.record(COVER, 20, rig.clock.seconds)
    elif outcome == "unavailable":
        rig.states.values[COVER] = State("unavailable")
    elif outcome == "already_today":
        rig.coordinator.astro_rule_last_run_day[(COVER, "R-ASTRO-001")] = rig.clock.wall.date().isoformat()
    evaluate_cover(rig, asyncio_run)
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


@pytest.mark.parametrize("fails", [False, True])
def test_manual_intervention_during_inflight_astro_survives_completion(rig, asyncio_run, fails):
    async def scenario():
        rig.states.values["input_boolean.auto"] = State("off")
        await rig.coordinator.async_start()
        rig.states.values["input_boolean.auto"] = State("on")
        rig.state_change(COVER, "open", 58)
        select_decision(rig, "R-ASTRO-001", 20)
        services = rig.hass.services
        services.entered, services.release = asyncio.Event(), asyncio.Event()
        if fails:
            services.error = RuntimeError("service failed")
        task = asyncio.create_task(rig.coordinator._async_evaluate_cover(
            rig.coordinator._build_snapshot(), rig.coordinator.config.covers[0], trigger="race"))
        await services.entered.wait()
        rig.clock.advance(1)
        rig.service("stop_cover", COVER, context=FakeContext(id="external"))
        expiry = rig.coordinator.manual_blocks.blocks[COVER].expires_at
        services.release.set()
        await task
        assert rig.coordinator.manual_blocks.blocks[COVER].expires_at == expiry
        assert rig.coordinator.last_decisions[COVER].reason_code == "MANUAL_BLOCK_ACTIVE"
        assert COVER not in rig.coordinator.tracker.last_targets
    asyncio_run(scenario())


@pytest.mark.parametrize("hour", [23, 2])
def test_night_expiry_waits_for_morning_anchor_and_daylight(rig, asyncio_run, hour):
    day = 18 if hour == 23 else 19
    rig.clock.wall = datetime(2026, 12, day, hour, tzinfo=UTC)
    rig.states.values["sun.sun"] = State("below_horizon", {"next_dawn": "2026-12-19T08:00:00+00:00"})
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    select_decision(rig, "R-PRES-002", 100)
    rig.clock.advance(10801)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="night"))
    assert rig.coordinator.last_decisions[COVER].reason_code == "MANUAL_NIGHT_BLOCK"
    assert all(call[2]["entity_id"] != COVER for call in rig.hass.services.calls)
    rig.clock.wall = datetime(2026, 12, 19, 8, 1, tzinfo=UTC)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="morning_before_sunrise"))
    assert rig.coordinator.last_decisions[COVER].reason_code == "MANUAL_NIGHT_BLOCK"
    rig.states.values["sun.sun"].state = "above_horizon"
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="day"))
    assert any(call[2]["entity_id"] == COVER for call in rig.hass.services.calls)


def test_unknown_sun_keeps_night_gate_after_timer(rig, asyncio_run):
    rig.states.values["sun.sun"] = State("unknown")
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    rig.clock.advance(10801)
    select_decision(rig, "R-PRES-002", 100)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="unknown_sun"))
    assert rig.coordinator.last_decisions[COVER].reason_code == "MANUAL_NIGHT_BLOCK"


def test_daytime_timer_expiry_resumes_normal_rule(rig, asyncio_run):
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    select_decision(rig, "R-PRES-002", 100)
    rig.clock.advance(10799)
    evaluate_cover(rig, asyncio_run)
    assert not rig.hass.services.calls
    rig.clock.advance(1)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="timer_expired"))
    assert any(call[2]["entity_id"] == COVER for call in rig.hass.services.calls)
    assert COVER not in rig.coordinator._night_gates


def test_missing_state_report_times_out_without_fabricating_manual_event(rig, asyncio_run):
    start(rig, asyncio_run)
    select_decision(rig)
    evaluate_cover(rig, asyncio_run)
    rig.clock.advance(61)
    assert not rig.coordinator._has_expected_move(COVER)
    assert not rig.coordinator.manual_blocks.blocks
    # A missing state report cannot establish that the physical cover moved.
    assert rig.states.get(COVER).attributes["current_position"] == 100


def test_evening_astro_really_precedes_presence_and_clears_timer(rig, asyncio_run):
    rig.clock.wall = datetime(2026, 12, 18, 17, 1, tzinfo=UTC)
    rig.states.values["sun.sun"] = State("below_horizon", {
        "next_dusk": "2026-12-19T17:00:00+00:00",
        "next_dawn": "2026-12-19T08:00:00+00:00",
    })
    rig.coordinator.config = replace(rig.coordinator.config, covers=(make_cover(presence_managed=True),))
    rig.states.values["input_boolean.presence"] = State("away")
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="real_astro"))
    assert rig.coordinator.last_decisions[COVER].rule_id == "R-ASTRO-001"
    assert rig.hass.services.calls[0][2]["position"] == rig.coordinator.config.covers[0].close_position
    assert not rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)
    assert rig.coordinator._night_gates[COVER].night_required


def test_presence_blocks_real_morning_astro_but_morning_gate_advances(rig, asyncio_run):
    rig.clock.wall = datetime(2026, 12, 19, 7, 0, tzinfo=UTC)
    rig.coordinator.config = replace(rig.coordinator.config, covers=(make_cover(weekend="08:00", presence_managed=True),))
    rig.states.values["sun.sun"] = State("below_horizon", {"next_dawn": "2026-12-19T09:00:00+00:00"})
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    rig.clock.advance(3600)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="weekend_morning"))
    assert not rig.hass.services.calls
    assert rig.coordinator._night_gates[COVER].anchor_reached
    assert rig.coordinator.manual_blocks.is_active(COVER, now=rig.clock.seconds)


def test_repeated_night_events_keep_original_anchor_and_restart_timer(rig, asyncio_run):
    rig.clock.wall = datetime(2026, 12, 18, 23, tzinfo=UTC)
    rig.states.values["sun.sun"] = State("below_horizon", {"next_dawn": "2026-12-19T08:00:00+00:00"})
    start(rig, asyncio_run)
    rig.state_change(COVER, "open", 58)
    anchor = rig.coordinator._night_gates[COVER].anchor
    rig.clock.advance(1800)
    rig.state_change(COVER, "open", 100)
    assert rig.coordinator._night_gates[COVER].anchor == anchor
    assert rig.coordinator.manual_blocks.blocks[COVER].expires_at == rig.clock.seconds + 10800


def test_stop_during_inflight_call_prevents_late_state_repopulation(rig, asyncio_run):
    async def scenario():
        rig.states.values["input_boolean.auto"] = State("off")
        await rig.coordinator.async_start()
        select_decision(rig, "R-ASTRO-001")
        services = rig.hass.services
        services.entered, services.release = asyncio.Event(), asyncio.Event()
        task = asyncio.create_task(rig.coordinator._async_evaluate_cover(
            rig.coordinator._build_snapshot(), rig.coordinator.config.covers[0], trigger="race"))
        await services.entered.wait()
        await rig.coordinator.async_stop()
        services.release.set()
        await task
        assert not rig.coordinator.tracker.last_targets
        assert not rig.coordinator.astro_rule_last_run_day
        assert not rig.coordinator._expected_moves
    asyncio_run(scenario())


def test_sensor_tracks_timer_and_night_gate_not_last_decision(rig, asyncio_run):
    rig.clock.wall = datetime(2026, 12, 18, 23, tzinfo=UTC)
    rig.states.values["sun.sun"] = State("below_horizon", {"next_dawn": "2026-12-19T08:00:00+00:00"})
    start(rig, asyncio_run)
    sensor = ASCLiteManualBlockSensor("entry", rig.coordinator, COVER, "Wohnzimmer")
    assert sensor.native_value is False
    rig.state_change(COVER, "open", 58)
    rig.coordinator.last_decisions[COVER] = runtime.RuntimeDecisionState("none", "AUTO_DISABLED", "suppressed")
    assert sensor.native_value is True
    assert sensor.extra_state_attributes["remaining_seconds"] == 10800
    assert sensor.extra_state_attributes["night_blocked"] is True
    rig.clock.advance(10801)
    assert sensor.native_value is True
    assert sensor.extra_state_attributes["timer_active"] is False
    assert sensor.extra_state_attributes["remaining_seconds"] == 0
    asyncio_run(rig.coordinator.async_clear_manual_block(COVER))
    assert sensor.native_value is False


def test_sensor_listener_notified_on_set_and_clear_and_unsubscribes(rig, asyncio_run):
    sensor = ASCLiteManualBlockSensor("entry", rig.coordinator, COVER, "Wohnzimmer")
    writes = []
    sensor.async_write_ha_state = lambda: writes.append(sensor.native_value)
    asyncio_run(sensor.async_added_to_hass())
    asyncio_run(rig.coordinator.async_set_manual_block(COVER, duration=30))
    asyncio_run(rig.coordinator.async_clear_manual_block(COVER))
    asyncio_run(sensor.async_will_remove_from_hass())
    asyncio_run(rig.coordinator.async_set_manual_block(COVER, duration=30))
    assert writes == [True, False]


def test_sensor_is_notified_when_timer_expires_on_evaluation(rig, asyncio_run):
    sensor = ASCLiteManualBlockSensor("entry", rig.coordinator, COVER, "Wohnzimmer")
    writes = []
    sensor.async_write_ha_state = lambda: writes.append(sensor.native_value)
    asyncio_run(sensor.async_added_to_hass())
    asyncio_run(rig.coordinator.async_set_manual_block(COVER, duration=30))
    rig.clock.advance(30)
    rig.states.values["input_boolean.auto"] = State("off")
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="timer"))
    assert writes == [True, False]


def test_sensor_notified_after_accepted_astro_clears_timer(rig, asyncio_run):
    start(rig, asyncio_run)
    sensor = ASCLiteManualBlockSensor("entry", rig.coordinator, COVER, "Wohnzimmer")
    writes = []
    sensor.async_write_ha_state = lambda: writes.append(sensor.native_value)
    asyncio_run(sensor.async_added_to_hass())
    rig.state_change(COVER, "open", 58)
    select_decision(rig, "R-ASTRO-001", 20)
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="astro"))
    assert writes == [True, False]


def test_sensor_notified_when_morning_and_daylight_release_night_gate(rig, asyncio_run):
    rig.clock.wall = datetime(2026, 12, 19, 2, tzinfo=UTC)
    rig.states.values["sun.sun"] = State("below_horizon", {"next_dawn": "2026-12-19T08:00:00+00:00"})
    start(rig, asyncio_run)
    sensor = ASCLiteManualBlockSensor("entry", rig.coordinator, COVER, "Wohnzimmer")
    writes = []
    sensor.async_write_ha_state = lambda: writes.append(sensor.native_value)
    asyncio_run(sensor.async_added_to_hass())
    rig.state_change(COVER, "open", 58)
    rig.clock.advance(6 * 3600 + 60)
    rig.states.values["sun.sun"].state = "above_horizon"
    rig.states.values["input_boolean.auto"] = State("off")
    asyncio_run(rig.coordinator.async_evaluate_once(trigger="morning"))
    assert writes == [True, False]