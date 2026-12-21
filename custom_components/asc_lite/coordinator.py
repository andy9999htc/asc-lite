"""Runtime coordinator for ASC Lite Home Assistant execution.

This module bridges the existing decision engine into Home Assistant runtime.
It runs a periodic evaluation loop, selects decisions per cover, and dispatches
cover commands through the existing dedupe-aware dispatch helper.
"""

from __future__ import annotations

import inspect
import logging as py_logging
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from time import monotonic
from typing import Any

try:
    from homeassistant.config_entries import ConfigEntry
    from homeassistant.core import Context, HomeAssistant, callback
    from homeassistant.helpers.event import async_track_time_interval
    from homeassistant.util import dt as dt_util
except ModuleNotFoundError:  # pragma: no cover - enables standalone/local tests
    ConfigEntry = Any  # type: ignore[assignment]
    HomeAssistant = Any  # type: ignore[assignment]
    Context = None  # type: ignore[assignment,misc]
    dt_util = None  # type: ignore[assignment]

    def callback(func: Any) -> Any:
        return func

    def async_track_time_interval(*args: Any, **kwargs: Any):  # type: ignore[misc]
        return lambda: None

from .engine.astro import evaluate_astro_rule, morning_anchor_for_today, next_morning_anchor
from .engine.dispatch import DispatchTracker
from .engine.manual import ManualBlockManager
from .engine.party import evaluate_party_rule
from .engine.position import denormalize_pct_to_native
from .engine.presence import evaluate_presence_rule
from .engine.shading import evaluate_lux_shading
from .engine.state import StateSnapshot
from .engine.types import Decision
from .logging import log_decision
from .models import CoverConfig, GlobalConfig

_UPDATE_INTERVAL = timedelta(seconds=30)
_EXPECTATION_SECONDS = 60.0
_MANUAL_BLOCK_REASON = "MANUAL_BLOCK_ACTIVE"
_SUPPRESSED_BY_MANUAL_RULES = {
    "R-LUX-001",
    "R-LUX-002",
    "R-PRES-002",
    "R-PRES-003",
}
_UNAVAILABLE_COVER_REASON = "COVER_UNAVAILABLE"
_ASTRO_ONCE_PER_DAY_REASON = "ASTRO_ALREADY_EXECUTED_TODAY"
_ASTRO_ONCE_PER_DAY_RULES = {"R-ASTRO-001", "R-ASTRO-002"}


@dataclass(slots=True)
class _ExpectedMove:
    start: float | None
    target: float
    expires_at: float
    context_id: str | None
    last_position: float | None
    moving: bool = False
    tolerance: float = 1.0


@dataclass(slots=True)
class _ManualNightGate:
    started_at: datetime
    anchor: datetime | None
    anchor_reached: bool = False
    night_required: bool = False


@dataclass(slots=True)
class RuntimeDecisionState:
    """Track last decision evidence for each cover."""

    rule_id: str = "none"
    reason_code: str = "none"
    result: str = "skipped"


@dataclass(slots=True)
class ASCLiteCoordinator:
    """Evaluate ASC-lite rules on a periodic schedule inside Home Assistant."""

    hass: HomeAssistant
    entry: ConfigEntry
    config: GlobalConfig
    logger: py_logging.Logger
    tracker: DispatchTracker = field(default_factory=DispatchTracker)
    manual_blocks: ManualBlockManager = field(default_factory=ManualBlockManager)
    last_target_positions: dict[str, int] = field(default_factory=dict)
    last_decisions: dict[str, RuntimeDecisionState] = field(default_factory=dict)
    astro_rule_last_run_day: dict[tuple[str, str], str] = field(default_factory=dict)
    _expected_moves: dict[str, _ExpectedMove] = field(default_factory=dict)
    _night_gates: dict[str, _ManualNightGate] = field(default_factory=dict)
    _generations: dict[str, int] = field(default_factory=dict)
    _in_flight: set[str] = field(default_factory=set)
    _own_context_ids: dict[str, float] = field(default_factory=dict)
    _active_manual_timers: set[str] = field(default_factory=set)
    _lifecycle_generation: int = 0
    _event_unsubscribers: list[Callable[[], None]] = field(default_factory=list)
    _listeners: list[Callable[[], None]] = field(default_factory=list)
    _unsub_interval: Any = None

    async def async_start(self) -> None:
        """Start periodic runtime evaluation for this config entry."""
        lifecycle_generation = self._lifecycle_generation
        bus = getattr(self.hass, "bus", None)
        if bus is not None:
            self._event_unsubscribers.append(bus.async_listen("state_changed", self._on_state_changed))
            self._event_unsubscribers.append(bus.async_listen("call_service", self._on_service_call))
        self.logger.info("ASC Lite coordinator.async_start: running initial evaluation")
        await self.async_evaluate_once(trigger="startup")
        if lifecycle_generation != self._lifecycle_generation:
            return
        self.logger.info("ASC Lite coordinator: initial evaluation complete, scheduling 30s interval")

        async def _async_tick(_now: Any) -> None:
            self.logger.debug("ASC Lite coordinator 30s tick: evaluating all covers")
            await self.async_evaluate_once(trigger="interval")

        self._unsub_interval = async_track_time_interval(self.hass, _async_tick, _UPDATE_INTERVAL)
        self.logger.info("ASC Lite coordinator: periodic timer registered")

    async def async_stop(self) -> None:
        """Stop periodic runtime evaluation for this config entry."""
        self.logger.info("ASC Lite coordinator.async_stop: stopping periodic evaluation")
        if self._unsub_interval is not None:
            self._unsub_interval()
            self._unsub_interval = None
        for unsubscribe in self._event_unsubscribers:
            unsubscribe()
        self._event_unsubscribers.clear()
        self._expected_moves.clear()
        self._own_context_ids.clear()
        self._night_gates.clear()
        self._active_manual_timers.clear()
        self.manual_blocks.blocks.clear()
        self.manual_blocks.internal_markers.clear()
        self.tracker.last_targets.clear()
        self.last_target_positions.clear()
        self.astro_rule_last_run_day.clear()
        self._lifecycle_generation += 1
        for cover in self.config.covers:
            self._generations[cover.entity_id] = self._generations.get(cover.entity_id, 0) + 1
        self.logger.info("ASC Lite coordinator: periodic timer cancelled")

    def add_listener(self, callback: Any) -> Any:
        """Register a callback invoked after each evaluation cycle."""
        self._listeners.append(callback)

        def _unsubscribe() -> None:
            try:
                self._listeners.remove(callback)
            except ValueError:
                return

        return _unsubscribe

    def get_cover_runtime_state(self, cover_id: str) -> RuntimeDecisionState:
        """Return the last runtime decision state for one cover."""
        return self.last_decisions.get(cover_id, RuntimeDecisionState())

    def contains_cover(self, cover_id: str) -> bool:
        """Return whether this coordinator manages the requested cover."""
        return any(item.entity_id == cover_id for item in self.config.covers)

    @callback
    def _on_state_changed(self, event: Any) -> None:
        data = event.data
        cover_id = data.get("entity_id")
        if not self.contains_cover(cover_id):
            return
        old, new = data.get("old_state"), data.get("new_state")
        if old is None or new is None:
            return
        old_state = str(old.state).lower()
        new_state = str(new.state).lower()
        if old_state in {"unknown", "unavailable", "none", ""} or new_state in {"unknown", "unavailable", "none", ""}:
            return
        old_pos, new_pos = _state_position(old), _state_position(new)
        position_changed = old_pos is not None and new_pos is not None and abs(new_pos - old_pos) > 0.01
        movement_changed = old_state != new_state and (
            new_state in {"opening", "closing"} or old_state in {"opening", "closing"}
            or {old_state, new_state} == {"open", "closed"}
        )
        if not position_changed and not movement_changed:
            return
        now = monotonic()
        expected = self._expected_moves.get(cover_id)
        if expected is not None and now >= expected.expires_at:
            self._expected_moves.pop(cover_id, None)
            self.logger.info("ASC Lite expectation expired: shutter=%s; later movement treated as external", cover_id)
            expected = None
        context = getattr(new, "context", None) or getattr(event, "context", None)
        user_id = getattr(context, "user_id", None)
        if expected is not None and not user_id and _matches_expected_move(expected, old_pos, new_pos, old_state, new_state):
            expected.last_position = new_pos if new_pos is not None else expected.last_position
            expected.moving = new_state in {"opening", "closing"}
            if new_pos is not None and abs(new_pos - expected.target) <= expected.tolerance and not expected.moving:
                self._expected_moves.pop(cover_id, None)
            return
        self._mark_manual_move(cover_id, "unexpected_state_change")

    @callback
    def _on_service_call(self, event: Any) -> None:
        data = event.data
        if data.get("domain") != "cover" or data.get("service") not in {
            "open_cover", "close_cover", "stop_cover", "set_cover_position"
        }:
            return
        service_data = data.get("service_data") or {}
        entity_ids = service_data.get("entity_id")
        if isinstance(entity_ids, str):
            entity_ids = [item.strip() for item in entity_ids.split(",")]
        if not isinstance(entity_ids, (list, tuple, set)):
            return  # Areas, devices and groups are not reliably resolvable here.
        context_id = getattr(getattr(event, "context", None), "id", None)
        now = monotonic()
        self._own_context_ids = {key: expiry for key, expiry in self._own_context_ids.items() if expiry > now}
        if context_id and context_id in self._own_context_ids:
            return
        for cover_id in entity_ids:
            if not isinstance(cover_id, str) or not self.contains_cover(cover_id):
                continue
            expected = self._expected_moves.get(cover_id)
            if expected is not None and context_id and context_id == expected.context_id:
                continue
            self._mark_manual_move(cover_id, "external_service_call")

    def _mark_manual_move(self, cover_id: str, reason: str, duration: int | None = None) -> None:
        now = monotonic()
        wall_now = _local_now()
        snapshot = self._build_snapshot()
        cover = next(item for item in self.config.covers if item.entity_id == cover_id)
        self._refresh_manual_gate(cover, snapshot, wall_now)
        gate = self._night_gates.get(cover_id)
        is_day = _sun_is_above_horizon(snapshot, self.config.sun_entity_id)
        if gate is None or gate.anchor_reached:
            gate = _ManualNightGate(wall_now, None, night_required=not is_day)
            self._night_gates[cover_id] = gate
        elif not is_day and not gate.night_required:
            gate.started_at = wall_now
            gate.night_required = True
        if gate.night_required and gate.anchor is None:
            gate.anchor = next_morning_anchor(snapshot, self.config.sun_entity_id, gate.started_at, cover.morning_open_weekend_time)
        seconds = self.config.manual_block_seconds if duration is None else duration
        record = self.manual_blocks.mark_manual_move(cover_id, now=now, duration_seconds=seconds)
        self._active_manual_timers.add(cover_id)
        self._generations[cover_id] = self._generations.get(cover_id, 0) + 1
        self._expected_moves.pop(cover_id, None)
        self.tracker.last_targets.pop(cover_id, None)
        self.last_target_positions.pop(cover_id, None)
        self.last_decisions[cover_id] = RuntimeDecisionState("manual_block", _MANUAL_BLOCK_REASON, "suppressed")
        self.logger.info("ASC Lite manual movement: shutter=%s reason=%s duration=%s expires_monotonic=%.1f night=%s anchor=%s", cover_id, reason, seconds, record.expires_at, gate.night_required, gate.anchor)
        self._notify_listeners()

    def _refresh_manual_gate(self, cover: CoverConfig, snapshot: StateSnapshot, now: datetime) -> None:
        if cover.entity_id in self._active_manual_timers and not self.manual_blocks.is_active(cover.entity_id, now=monotonic()):
            self._active_manual_timers.discard(cover.entity_id)
            self.logger.info("ASC Lite manual timer expired: shutter=%s", cover.entity_id)
        gate = self._night_gates.get(cover.entity_id)
        if gate is None:
            return
        if not gate.night_required and not self.manual_blocks.is_active(cover.entity_id, now=monotonic()):
            if _sun_is_above_horizon(snapshot, self.config.sun_entity_id):
                self._night_gates.pop(cover.entity_id, None)
                self.logger.info("ASC Lite manual block expired: shutter=%s", cover.entity_id)
                return
            gate.started_at = now
            gate.night_required = True
        if gate.night_required and not gate.anchor_reached:
            if gate.anchor is None:
                today_anchor = morning_anchor_for_today(snapshot, self.config.sun_entity_id, now, cover.morning_open_weekend_time)
                if today_anchor is not None and gate.started_at < today_anchor <= now:
                    gate.anchor = today_anchor
                else:
                    gate.anchor = next_morning_anchor(snapshot, self.config.sun_entity_id, gate.started_at, cover.morning_open_weekend_time)
            if gate.anchor is not None and now >= gate.anchor:
                gate.anchor_reached = True
                self.logger.info("ASC Lite morning anchor reached: shutter=%s anchor=%s", cover.entity_id, gate.anchor)
        if gate.anchor_reached and not self.manual_blocks.is_active(cover.entity_id, now=monotonic()) and _sun_is_above_horizon(snapshot, self.config.sun_entity_id):
            self._night_gates.pop(cover.entity_id, None)

    async def async_set_party_mode(self, enabled: bool) -> None:
        """Set the configured party-mode helper and trigger immediate re-evaluation."""
        await self._async_set_helper_state(self.config.party_mode_entity_id, enabled)
        await self.async_evaluate_once(trigger="service_set_party_mode")

    async def async_set_auto_enabled(self, enabled: bool) -> None:
        """Set the configured auto-enabled helper and trigger immediate re-evaluation."""
        await self._async_set_helper_state(self.config.auto_enabled_entity_id, enabled)
        await self.async_evaluate_once(trigger="service_set_auto_enabled")

    async def async_set_manual_block(
        self,
        cover_id: str,
        *,
        duration: int | None = None,
        reason: str | None = None,
    ) -> None:
        """Set manual block state for one cover and notify listeners immediately."""
        if not self.contains_cover(cover_id):
            return
        self._mark_manual_move(cover_id, reason or "manual_service", duration)

    async def async_clear_manual_block(self, cover_id: str) -> None:
        """Clear manual block state for one cover and notify listeners."""
        if not self.contains_cover(cover_id):
            return
        self.manual_blocks.blocks.pop(cover_id, None)
        self._active_manual_timers.discard(cover_id)
        self._night_gates.pop(cover_id, None)
        self._generations[cover_id] = self._generations.get(cover_id, 0) + 1
        self.last_decisions[cover_id] = RuntimeDecisionState(
            rule_id="manual_block",
            reason_code="MANUAL_BLOCK_CLEARED",
            result="executed",
        )
        self.logger.info("ASC Lite manual block cleared: shutter=%s", cover_id)
        self._notify_listeners()

    async def async_evaluate_once(self, *, trigger: str) -> None:
        """Run one full decision pass for all configured covers."""
        lifecycle_generation = self._lifecycle_generation
        self.logger.debug("ASC Lite evaluation cycle starting: trigger=%s covers=%d", trigger, len(self.config.covers))
        snapshot = self._build_snapshot()
        now = _local_now()
        for cover in self.config.covers:
            self._refresh_manual_gate(cover, snapshot, now)

        if not _is_truthy(snapshot.get(self.config.auto_enabled_entity_id, True)):
            for cover in self.config.covers:
                self.last_decisions[cover.entity_id] = RuntimeDecisionState(
                    rule_id="none",
                    reason_code="AUTO_DISABLED",
                    result="suppressed",
                )
                log_decision(
                    self.logger,
                    cover.entity_id,
                    trigger,
                    None,
                    result="auto_disabled",
                    metadata={"reason_code": "AUTO_DISABLED"},
                )
            self._notify_listeners()
            return

        for cover in self.config.covers:
            if lifecycle_generation != self._lifecycle_generation:
                return
            current_snapshot = self._build_snapshot()
            if not _is_truthy(current_snapshot.get(self.config.auto_enabled_entity_id, True)):
                break
            self._refresh_manual_gate(cover, current_snapshot, _local_now())
            await self._async_evaluate_cover(current_snapshot, cover, trigger=trigger)
        self._notify_listeners()

    async def _async_evaluate_cover(
        self,
        snapshot: StateSnapshot,
        cover: CoverConfig,
        *,
        trigger: str,
    ) -> None:
        cover_id = cover.entity_id
        generation = self._generations.get(cover_id, 0)
        decision = self._evaluate_cover(snapshot, cover)
        if decision is None:
            self.last_decisions[cover_id] = RuntimeDecisionState()
            log_decision(self.logger, cover_id, trigger, None, result="no_match")
            return

        if decision.rule_id == "R-PARTY-001":
            self.last_decisions[cover_id] = RuntimeDecisionState(decision.rule_id, decision.reason_code, "suppressed")
            log_decision(self.logger, cover_id, trigger, decision, result="party_block")
            return

        if self._should_suppress_by_manual_block(cover_id, decision):
            self.last_decisions[cover_id] = RuntimeDecisionState(
                rule_id=decision.rule_id,
                reason_code=_MANUAL_BLOCK_REASON,
                result="suppressed",
            )
            log_decision(
                self.logger,
                cover_id,
                trigger,
                decision,
                result="manual_block_active",
                metadata={"reason_code": _MANUAL_BLOCK_REASON},
            )
            return

        gate = self._night_gates.get(cover_id)
        if decision.rule_id in _SUPPRESSED_BY_MANUAL_RULES and gate is not None and (
            (gate.night_required and not gate.anchor_reached)
            or not _sun_is_above_horizon(snapshot, self.config.sun_entity_id)
        ):
            self.last_decisions[cover_id] = RuntimeDecisionState(decision.rule_id, "MANUAL_NIGHT_BLOCK", "suppressed")
            log_decision(self.logger, cover_id, trigger, decision, result="manual_night_block", metadata={"reason_code": "MANUAL_NIGHT_BLOCK"})
            return

        if not _is_cover_available(self.hass, cover_id):
            self.last_decisions[cover_id] = RuntimeDecisionState(
                rule_id=decision.rule_id,
                reason_code=_UNAVAILABLE_COVER_REASON,
                result="suppressed",
            )
            log_decision(
                self.logger,
                cover_id,
                trigger,
                decision,
                result="cover_unavailable",
                metadata={"reason_code": _UNAVAILABLE_COVER_REASON},
            )
            return

        if self._should_suppress_astro_once_per_day(cover_id, decision):
            self.last_decisions[cover_id] = RuntimeDecisionState(
                rule_id=decision.rule_id,
                reason_code=_ASTRO_ONCE_PER_DAY_REASON,
                result="suppressed",
            )
            log_decision(
                self.logger,
                cover_id,
                trigger,
                decision,
                result="astro_once_per_day",
                metadata={"reason_code": _ASTRO_ONCE_PER_DAY_REASON},
            )
            return

        native_target = denormalize_pct_to_native(
            float(decision.target_position or 0),
            cover.scale,
            invert=self.config.invert_positions_global,
        )

        now = monotonic()
        outstanding = self._expected_moves.get(cover_id)
        if (
            decision.rule_id not in _ASTRO_ONCE_PER_DAY_RULES
            and outstanding is not None
            and now < outstanding.expires_at
            and outstanding.target == native_target
        ):
            self.last_decisions[cover_id] = RuntimeDecisionState(decision.rule_id, "MOVE_IN_PROGRESS", "suppressed")
            log_decision(self.logger, cover_id, trigger, decision, result="move_in_progress")
            return
        if cover_id in self._in_flight or self.tracker.should_dedupe(cover_id, native_target, now):
            self.last_decisions[cover_id] = RuntimeDecisionState(decision.rule_id, "DISPATCH_DUPLICATE", "suppressed")
            log_decision(self.logger, cover_id, trigger, decision, result="dispatch_duplicate")
            return
        if generation != self._generations.get(cover_id, 0):
            return

        context = Context() if Context is not None else None
        lifecycle_generation = self._lifecycle_generation
        astro_run_day = _local_now().date().isoformat()
        context_id = getattr(context, "id", None)
        if context_id:
            self._own_context_ids[context_id] = now + _EXPECTATION_SECONDS
        start = _read_cover_position_pct(snapshot, cover_id)
        expected = _ExpectedMove(
            start, float(native_target), now + _EXPECTATION_SECONDS, context_id, start,
            tolerance=cover.scale / 100,
        )
        self._expected_moves[cover_id] = expected
        self._in_flight.add(cover_id)
        try:
            kwargs: dict[str, Any] = {"blocking": True}
            if context is not None and _accepts_context(self.hass.services.async_call):
                kwargs["context"] = context
            result = self.hass.services.async_call(
                "cover", "set_cover_position", {"entity_id": cover_id, "position": native_target}, **kwargs
            )
            if inspect.isawaitable(result):
                await result
        except Exception:
            if self._expected_moves.get(cover_id) is expected:
                self._expected_moves.pop(cover_id, None)
            if lifecycle_generation == self._lifecycle_generation and generation == self._generations.get(cover_id, 0):
                self.last_decisions[cover_id] = RuntimeDecisionState(decision.rule_id, "DISPATCH_FAILED", "failed")
            self.logger.exception("ASC Lite cover service failed: shutter=%s rule=%s", cover_id, decision.rule_id)
            return
        finally:
            self._in_flight.discard(cover_id)

        if lifecycle_generation != self._lifecycle_generation:
            return
        unchanged = generation == self._generations.get(cover_id, 0)
        if unchanged:
            self.tracker.record(cover_id, native_target, now)
            self.last_target_positions[cover_id] = int(decision.target_position or 0)
        if decision.rule_id in _ASTRO_ONCE_PER_DAY_RULES:
            self.astro_rule_last_run_day[(cover_id, decision.rule_id)] = astro_run_day
            if unchanged:
                self.manual_blocks.blocks.pop(cover_id, None)
                self._active_manual_timers.discard(cover_id)
                gate = self._night_gates.pop(cover_id, None)
                if gate is not None and not _sun_is_above_horizon(snapshot, self.config.sun_entity_id):
                    wall_now = _local_now()
                    if decision.rule_id == "R-ASTRO-002":
                        self._night_gates[cover_id] = _ManualNightGate(wall_now, None, anchor_reached=True, night_required=True)
                    else:
                        self._night_gates[cover_id] = _ManualNightGate(
                            wall_now, next_morning_anchor(snapshot, self.config.sun_entity_id, wall_now, cover.morning_open_weekend_time), night_required=True
                        )
                self.logger.info("ASC Lite manual block cleared by accepted astro service: shutter=%s", cover_id)
        if not unchanged:
            self.logger.info("ASC Lite service completed after manual intervention: shutter=%s", cover_id)
            return
        dispatch_state = "executed"
        self.last_decisions[cover_id] = RuntimeDecisionState(
            rule_id=decision.rule_id,
            reason_code=decision.reason_code,
            result=dispatch_state,
        )
        log_decision(
            self.logger,
            cover_id,
            trigger,
            decision,
            result=dispatch_state,
            metadata={"native_target": native_target},
        )

    def _evaluate_cover(self, snapshot: StateSnapshot, cover: CoverConfig) -> Decision | None:
        cover_id = cover.entity_id
        terrace_cover_ids = {
            item.entity_id
            for item in self.config.covers
            if _is_terrace_cover(item.entity_id, item.name)
        }

        party_decision = evaluate_party_rule(
            cover_id,
            snapshot,
            party_mode_entity_id=self.config.party_mode_entity_id,
            terrace_cover_ids=terrace_cover_ids,
        )
        if party_decision is not None:
            return party_decision

        forced_open_ids = {
            item.entity_id
            for item in self.config.covers
            if item.presence_managed
        }
        kids_cover_ids = {
            item.entity_id
            for item in self.config.covers
            if item.presence_managed
        }

        astro_decision = evaluate_astro_rule(
            cover_id,
            snapshot,
            sun_entity_id=self.config.sun_entity_id,
            close_position=cover.close_position,
            morning_open_weekend_time=cover.morning_open_weekend_time,
            current_datetime=_local_now(),
            current_position=_effective_cover_position_pct(
                snapshot,
                cover_id,
                self.last_target_positions.get(cover_id) if self._has_expected_move(cover_id) else None,
            ),
            valid_cover_ids={item.entity_id for item in self.config.covers},
            presence_entity_id=self.config.presence_entity_id,
            presence_blocks_morning_open_for=kids_cover_ids,
        )
        if astro_decision is not None:
            return astro_decision

        presence_decision = evaluate_presence_rule(
            cover_id,
            snapshot,
            presence_entity_id=self.config.presence_entity_id,
            forced_open_cover_ids=forced_open_ids,
        )
        if presence_decision is not None:
            return presence_decision

        lux_entity_id = _resolve_lux_entity_id(self.config, cover_id)
        if lux_entity_id:
            lux_decision = evaluate_lux_shading(
                cover_id,
                snapshot,
                lux_entity_id=lux_entity_id,
                sun_entity_id=self.config.sun_entity_id,
                temp_entity_id=self.config.outdoor_temp_entity_id,
                min_temp_c=(cover.shading.thresholds.min_temp_c or 18.0),
                azimuth_min=cover.shading.azimuth_min,
                azimuth_max=cover.shading.azimuth_max,
                elevation_min=cover.shading.elevation_min,
                elevation_max=cover.shading.elevation_max,
                enter_lux=cover.shading.thresholds.lux_enter,
                exit_lux=cover.shading.thresholds.lux_exit,
                shading_position=cover.shading_position,
                non_terrace_cover_ids={
                    item.entity_id
                    for item in self.config.covers
                    if not _is_terrace_cover(item.entity_id, item.name)
                },
                current_position=_effective_cover_position_pct(
                    snapshot, cover_id,
                    self.last_target_positions.get(cover_id) if self._has_expected_move(cover_id) else None,
                ),
            )
            if lux_decision is not None:
                return lux_decision

        return None

    def _build_snapshot(self) -> StateSnapshot:
        raw: dict[str, Any] = {}

        for cover in self.config.covers:
            raw[cover.entity_id] = _read_state_value(self.hass, cover.entity_id)

        raw[self.config.sun_entity_id] = _read_state_value(self.hass, self.config.sun_entity_id)
        raw[self.config.presence_entity_id] = _read_state_value(self.hass, self.config.presence_entity_id)
        raw[self.config.auto_enabled_entity_id] = _read_state_value(self.hass, self.config.auto_enabled_entity_id)
        raw[self.config.party_mode_entity_id] = _read_state_value(self.hass, self.config.party_mode_entity_id)

        if self.config.outdoor_temp_entity_id:
            raw[self.config.outdoor_temp_entity_id] = _read_state_value(
                self.hass,
                self.config.outdoor_temp_entity_id,
            )
        if self.config.lux_wz_entity_id:
            raw[self.config.lux_wz_entity_id] = _read_state_value(self.hass, self.config.lux_wz_entity_id)
        if self.config.lux_ez_entity_id:
            raw[self.config.lux_ez_entity_id] = _read_state_value(self.hass, self.config.lux_ez_entity_id)

        return StateSnapshot(values=raw)

    def _has_expected_move(self, cover_id: str) -> bool:
        expected = self._expected_moves.get(cover_id)
        if expected is not None and monotonic() >= expected.expires_at:
            self._expected_moves.pop(cover_id, None)
            self.logger.info("ASC Lite expectation timed out: shutter=%s", cover_id)
            return False
        return expected is not None

    def _notify_listeners(self) -> None:
        for listener in list(self._listeners):
            try:
                listener()
            except Exception:  # pragma: no cover - defensive guard for HA callbacks
                self.logger.exception("ASC Lite listener callback failed")

    async def _async_set_helper_state(self, helper_entity_id: str, enabled: bool) -> None:
        service = "turn_on" if enabled else "turn_off"
        result = self.hass.services.async_call(
            "homeassistant",
            service,
            {"entity_id": helper_entity_id},
            blocking=True,
        )
        if inspect.isawaitable(result):
            await result

    def _should_suppress_by_manual_block(self, cover_id: str, decision: Decision) -> bool:
        if decision.rule_id not in _SUPPRESSED_BY_MANUAL_RULES:
            return False
        self.manual_blocks.clear_expired(now=monotonic())
        return self.manual_blocks.is_active(cover_id, now=monotonic())

    def _should_suppress_astro_once_per_day(self, cover_id: str, decision: Decision) -> bool:
        if decision.rule_id not in _ASTRO_ONCE_PER_DAY_RULES:
            return False
        today = _local_now().date().isoformat()
        key = (cover_id, decision.rule_id)
        return self.astro_rule_last_run_day.get(key) == today

    def _mark_astro_executed_today(self, cover_id: str, decision: Decision) -> None:
        if decision.rule_id not in _ASTRO_ONCE_PER_DAY_RULES:
            return
        today = _local_now().date().isoformat()
        self.astro_rule_last_run_day[(cover_id, decision.rule_id)] = today


def _local_now() -> datetime:
    return dt_util.now() if dt_util is not None else datetime.now().astimezone()


def _accepts_context(service_call: Any) -> bool:
    """Keep simple standalone service doubles usable even if HA is installed."""
    try:
        parameters = inspect.signature(service_call).parameters.values()
        return any(p.name == "context" or p.kind == inspect.Parameter.VAR_KEYWORD for p in parameters)
    except (TypeError, ValueError):
        return True


def _read_state_value(hass: HomeAssistant, entity_id: str) -> Any:
    """Read one entity value from HA state machine with sun/cover conveniences."""
    states = getattr(hass, "states", None)
    state = states.get(entity_id) if states is not None else None
    if state is None:
        return None

    if entity_id.startswith("sun."):
        return {
            "state": state.state,
            "elevation": state.attributes.get("elevation"),
            "azimuth": state.attributes.get("azimuth"),
            "next_dawn": state.attributes.get("next_dawn"),
            "next_dusk": state.attributes.get("next_dusk"),
            "next_rising": state.attributes.get("next_rising"),
            "next_setting": state.attributes.get("next_setting"),
        }

    if entity_id.startswith("cover."):
        if "current_position" in state.attributes:
            return state.attributes.get("current_position")
        return state.state

    return state.state


def _read_cover_position_pct(snapshot: StateSnapshot, cover_id: str) -> float | None:
    value = snapshot.get(cover_id)
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value).strip())
    except ValueError:
        return None


def _state_position(state: Any) -> float | None:
    value = getattr(state, "attributes", {}).get("current_position")
    try:
        position = float(value)
    except (TypeError, ValueError):
        return None
    return position if 0 <= position <= 100 else None


def _matches_expected_move(
    expected: _ExpectedMove,
    old_pos: float | None,
    new_pos: float | None,
    old_state: str,
    new_state: str,
) -> bool:
    """Classify only movement compatible with the outstanding HA target.

    A same-direction physical intervention remains inherently ambiguous.
    Positions are compared in the HA service/state coordinate system, not
    blindly normalized again using the configured native device scale.
    """
    start = expected.start
    previous = expected.last_position if expected.last_position is not None else old_pos
    if start is None or previous is None:
        return new_pos is not None and abs(new_pos - expected.target) <= expected.tolerance
    direction = expected.target - start
    if new_state == "opening" and direction <= 0:
        return False
    if new_state == "closing" and direction >= 0:
        return False
    if new_pos is None:
        return new_state in {"opening", "closing"}
    delta = new_pos - previous
    if direction == 0:
        return abs(new_pos - expected.target) <= expected.tolerance
    if delta * direction < -0.01:
        return False
    if (new_pos - expected.target) * direction > expected.tolerance * abs(direction):
        return False
    reached = abs(new_pos - expected.target) <= expected.tolerance
    if new_state not in {"opening", "closing"} and not reached:
        return False
    return True


def _sun_is_above_horizon(snapshot: StateSnapshot, sun_entity_id: str) -> bool:
    sun = snapshot.get(sun_entity_id)
    return isinstance(sun, dict) and str(sun.get("state", "")).lower() == "above_horizon"


def _effective_cover_position_pct(
    snapshot: StateSnapshot,
    cover_id: str,
    fallback_target: int | None,
) -> float | None:
    """Return the best-known current cover position for rule evaluation.

    The caller supplies a fallback only while an expected command is active.
    """
    current_position = _read_cover_position_pct(snapshot, cover_id)
    if current_position is not None and fallback_target is not None:
        if abs(current_position - float(fallback_target)) >= 1:
            # Keep the last commanded target until the live state catches up.
            return float(fallback_target)
    return current_position if current_position is not None else (
        float(fallback_target) if fallback_target is not None else None
    )


def _is_truthy(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return False
    lowered = str(value).strip().lower()
    return lowered in {"1", "true", "on", "open", "yes", "home", "present"}


def _is_terrace_cover(entity_id: str, name: str) -> bool:
    marker = f"{entity_id} {name}".lower()
    return "terrasse" in marker or "terrace" in marker


def _resolve_lux_entity_id(config: GlobalConfig, cover_id: str) -> str | None:
    lowered = cover_id.lower()
    if "wohnzimmer" in lowered or "terrasse" in lowered:
        return config.lux_wz_entity_id or config.lux_ez_entity_id
    return config.lux_ez_entity_id or config.lux_wz_entity_id


def _is_cover_available(hass: HomeAssistant, cover_id: str) -> bool:
    """Return whether a cover entity is currently available in Home Assistant."""
    state = hass.states.get(cover_id)
    if state is None:
        return False

    lowered = str(state.state).strip().lower()
    return lowered not in {"", "unknown", "unavailable", "none"}
