# asc-lite

**Unofficial Home Assistant custom integration for deterministic shutter automation (ASC-lite).**

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://hacs.xyz/)
[![Open your Home Assistant instance and open a repository inside HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andy9999htc&repository=asc-lite&category=integration)

ASC-lite is a focused Home Assistant integration that implements the required subset of ASC behavior for this installation: astro open/close, per-shutter time windows, per-shutter shading thresholds, party handling, and manual block behavior.

> **Disclaimer:** This is an unofficial community project. It is not endorsed by or affiliated with Home Assistant, FHEM, or any shutter hardware vendor.

## Changelog

### v0.6.22

- Paused lux shading-in and shading-out when a configured outdoor temperature sensor is missing or reports an invalid value, preventing unwanted movements during sensor outages.
- Resumed normal shading evaluation when a valid temperature returns, while preserving operation without a configured temperature sensor and keeping other rules independent.
- Added debug logging and regression coverage for sensor outages, recovery, and Astro behavior.

### v0.6.21

- Added event-based manual movement detection for configured covers, with a 60-second expected-movement window for ASC-issued commands and per-cover manual blocking.
- Increased the default manual-block duration to three hours and added a one-time migration of existing 3600-second settings.
- Made eligible Astro open/close actions take precedence over manual blocks, with per-cover night suppression and daytime resumption after manual movement.
- Added manual-block diagnostics and regression coverage for migration, event handling, Astro precedence, and night/day behavior.
- Corrected the manual-block engine default and the party-mode fallback for unknown cover positions.

### v0.6.20

- Added the root `hacs.json` metadata file so HACS can discover and display the ASC Lite integration correctly.
- Kept the existing manifest and README rendering configuration aligned with HACS.

### v0.6.19

- Fixed rule priority for presence-managed covers: Astro evening-close now wins over the presence-away forced-open decision inside the sunset grace window.
- Preserved presence-away forced-open behavior outside Astro decision windows and kept the morning presence-home blocker unchanged.
- Added coordinator regression coverage for `R-ASTRO-001` precedence over `R-PRES-002` when presence is away.

### v0.6.18

- Replaced hardcoded kids/bedroom suffix detection with explicit per-cover config flag `presence_managed` for presence-away forced-open and morning-open blocking.
- Added model and coordinator regression coverage for config-driven presence-managed cover selection.

### v0.6.17

- Added optional per-cover weekend morning open time (`morning_open_weekend_time`, format `HH:MM`).
- `R-ASTRO-002` now supports weekend fixed-time windows per cover while keeping sunrise-based behavior on weekdays.
- Kept the existing kids/bedroom presence blocker behavior unchanged: morning open remains blocked when presence is home.
- Added model/runtime regression coverage and coordinator wiring tests for weekend fixed-time forwarding and guard behavior.

### v0.6.16

- Removed the obsolete terrace window protection mode and all related config/runtime references.
- Cleaned the config flow, runtime model, engine exports, and tests so the project no longer exposes the deprecated window-protection feature.

### v0.6.15

- Revert back latest changes in 0.6.14 

### v0.6.14

- Added automatic inversion for terrace window contact sensors whose entity id ends with `_contact`, so `contact: true` is treated as closed.
- Added regression coverage for both inverted contact-sensor behavior and the existing open/closed window rule path.

### v0.6.13

- Fixed lux restore regression after evening close: `R-LUX-002` is no longer triggered when covers are at close position and not actually in shading position.
- Kept lux gating behavior range-based for azimuth/elevation while improving sun-angle extraction from nested sun payload attributes.
- Added regression coverage for the evening-close/lux-restore edge case.

### v0.6.12

- Fixed astro parsing compatibility so both `next_dawn`/`next_dusk` and legacy `next_rising`/`next_setting` snapshot keys are accepted.
- Updated sun snapshot payload mapping to expose both dawn/dusk and rising/setting attributes for stable runtime/test behavior.
- Fixed lux shading restore behavior: covers now trigger `R-LUX-002` not only on `lux_exit`, but also when azimuth/elevation/temperature leave the configured shading window after a prior shading-in.

### v0.6.11

- Updated astro time parsing to use `sun` attributes `next_dawn` and `next_dusk` for morning/evening rule windows.
- Keeps sunrise/sunset based open/close evaluation aligned with the adjusted Home Assistant sun timestamp fields.

### v0.6.10

- Enforced astro morning-open and evening-close as time-window must-rules independent of current cover position.
- Added runtime once-per-day guard for astro decisions per cover/rule with suppression reason `ASTRO_ALREADY_EXECUTED_TODAY`.
- Updated standalone validation script to demonstrate sunrise/sunset window based astro decisions.
- Aligned decision documentation with runtime behavior in `ASC_LITE_DECISION_TABLE.md`.

### v0.6.9

- Changed astro open/close to time-window matching based on `sun.next_rising` and `sun.next_setting` so `R-ASTRO-001` and `R-ASTRO-002` no longer depend on sun elevation.
- Added regression coverage for time-based astro matching in morning and evening windows.

### v0.6.8

- Added evening-close time window guard: `R-ASTRO-001` is now allowed only until `sun.next_setting + 10 minutes` and skipped afterwards.
- Extended sun snapshot payload with `next_setting` to support deterministic evening window evaluation.
- Added regression coverage for evening close behavior before and after the sunset grace-window cutoff.

### v0.6.7

- Replaced fixed morning-open cutoff with dynamic sunrise-window logic: `R-ASTRO-002` is now allowed only until `sun.next_rising + 10 minutes`.
- Added robust sunrise anchoring for daytime evaluations when Home Assistant already reports the next day's `next_rising`.
- Kept close-target proximity guard for morning-open so custom `close_position` values remain stable with Lux shading.
- Added regression coverage for sunrise grace-window behavior before/after cutoff.

### v0.6.6

- Fixed daytime astro morning-open behavior so it no longer suppresses Lux shading after the cover is already open.
- Added regression coverage to ensure astro only drives the morning transition from a closed state.
- Kept evening astro close unchanged.

### v0.6.5

- Added per-cover position settings in config JSON: `close_position` and `shading_position`.
- Kept `open_position` fixed at 100 by design.
- Wired runtime evaluation to use per-cover target positions for astro close and lux shading in.
- Added explicit unit tests for per-cover position defaults, per-cover overrides, and 0..100 range validation.

### v0.6.0

- Refactored presence logic to use blocker pattern: presence now blocks astro morning open for kids when presence=home instead of acting as standalone away/home actions.
- Removed R-PRES-001 (Presence Away Close) and R-PRES-003 (Presence Home Open) rules from priority matrix.
- Kept R-PRES-002 (Presence Away Forced Open) for kids-only shutters to maintain away state protection.
- Extended astro morning open evaluation with presence blocker: kids' shutters are prevented from opening when presence=home.
- Added comprehensive INFO/DEBUG logging throughout coordinator lifecycle and periodic evaluation loop.
- Created deploy-to-ha.ps1 PowerShell script for faster local development workflow with SSH-based file sync to Raspberry Pi.
- Updated decision table and engine to reflect new presence role as gate/blocker rather than independent action generator.
- All runtime behavior validated in production Home Assistant environment.

### v0.5.5

- Added availability guard in runtime dispatch path so unavailable/missing covers are skipped before calling `cover.set_cover_position`.
- Added regression coverage to ensure unavailable covers are marked as suppressed with reason `COVER_UNAVAILABLE` and do not receive dispatch calls.

### v0.5.0

- Added Home Assistant runtime coordinator wiring with periodic evaluation and live dispatch path.
- Added real diagnostic sensor/switch entities and runtime service handlers (`set_manual_block`, `clear_manual_block`, `set_party_mode`, `set_auto_enabled`).
- Added runtime smoke and service tests for entity visibility, service registration, and first live evaluation behavior.

### v0.4.1

- Fixed public metadata consistency for HACS by pointing manifest documentation and issue tracker URLs to the real repository.
- Added a follow-up maintenance release so HACS installations pick up the corrected metadata from a fresh tag.

### v0.4.0

- Completed M4 stabilization and pilot acceptance work.
- Added M4 acceptance coverage for scale/inversion, terrace party/window safety, presence-away forced-open, and astro/lux gating.
- Added a rollout package with helper services and pilot evidence tracking in the project docs.
- Updated backlog and README status for release-readiness after the MVP rule and pilot validation phases.

### v0.3.0

- Completed M3 MVP rule set: terrace window protection, party gating, astro open/close, presence handling, and lux shading.
- Added reason-code decision logging for rule-level evidence and local pilot validation.
- Extended standalone validation with M3 dry-run checks and logging output.
- Updated backlog and README project status to reflect M3 completion and the M4 stabilization phase.

### v0.2.5

- Completed M2 command dispatch and manual-block milestone.
- Added deduplicating dispatch logic for cover target commands.
- Added manual-block handling and expiry for auto-suppression rules. Automatic event-based detection was added later; see the current behavior below.
- Added diagnostic sensor and switch helpers for rule decisions and manual-block state.
- Extended standalone validation with M1/M2 dry-run examples and local regression coverage.

### v0.2.0

- Completed M1 core decision engine milestone.
- Added deterministic rule priority evaluation with stable winning rule selection.
- Added state snapshot layer with unknown/unavailable fallback handling.
- Added unit tests for rule priority and snapshot behavior.
- Extended standalone local validation with M1 engine dry-run checks.

### v0.1.0

- Initial repository bootstrap.
- Added Home Assistant integration skeleton in custom_components/asc_lite.
- Added config flow and options flow foundation.
- Added typed runtime models and validation for global and per-cover settings.
- Added first project documentation set in repository root.

## Features

- Config flow setup directly in Home Assistant UI.
- Options flow for updating global settings and per-cover configuration.
- Typed configuration validation:
  - required entity bindings
  - per-cover scale validation (0..100 or 0..10)
  - per-shutter shading settings validation
- Architecture targets deterministic rule priority and reason-code based decisions.
- No hardcoded Home Assistant entity IDs in integration source.

## Rule behavior (current)

The behavior below describes the current working tree, not necessarily an installed release.

- Morning open (`R-ASTRO-002`) and evening close (`R-ASTRO-001`) are time-window based must-rules.
- Morning open uses sunrise on weekdays: from `sun.next_dawn` until `sun.next_dawn + 10 minutes`.
- Morning open can use per-cover fixed weekend times (`morning_open_weekend_time`) on Saturday/Sunday with the same `+10 minutes` grace window.
- Evening close is allowed from `sun.next_dusk` until `sun.next_dusk + 10 minutes`.
- Runtime remains backward-compatible with `sun.next_rising` / `sun.next_setting` snapshots.
- Astro open/close decisions are executed at most once per local day per cover and per astro rule in runtime.
- When a configured outdoor temperature sensor is missing or has an invalid value (including `unknown`, `unavailable`, NaN or infinity), both lux shading-in and shading-out are paused. An already dispatched movement is not stopped. When a valid reading returns, shading is evaluated normally at the next cycle, without an additional delay; other rules remain independent. If no outdoor temperature sensor is configured, shading runs without a temperature gate.
- Functional blockers include:
  - Presence blocker for covers with `presence_managed=true` in morning open (`presence=home` blocks `R-ASTRO-002`).
  - Party precedence behavior for terrace shutters (handled by `R-PARTY-001` before astro).
  - Manual blocks suppress normal movements, but not eligible Astro movements; see the per-cover behavior below.

The current rule matrix and precedence are documented in `ASC_LITE_DECISION_TABLE.md`.

## Manual override: current behavior

- The configurable duration is global, with a default of **10800 seconds (3 hours)**; each shutter has its own independent block and timer. `asc_lite.set_manual_block` accepts an optional `duration` in seconds; when omitted, it uses the configured duration. Another detected manual movement restarts that shutter's timer. `asc_lite.clear_manual_block` clears that shutter's manual timer and additional day/night suppression; it does not stop a movement already dispatched.
- Detection uses Home Assistant state events, including a change in `current_position` when the cover state stays `open`, and external open, close, stop or position service calls addressed directly to configured cover entity IDs. Initial, unknown or unavailable states and unrelated attribute changes alone are not manual movements. Area, device or group service targets are not reliably resolved by this listener.
- An ASC-issued movement has a **60-second expected internal movement window** from dispatch. State reports are compared with the start, target and direction; a state context with a user ID is treated as external. ASC service-call contexts are also used to avoid classifying its own service calls as external. A report is not internal merely because it arrives within the window; unexpected or late reports can be classified as external and logged. The separate dispatch deduplication interval remains **30 seconds**.
- Recognition has unavoidable limits: some devices report only their final position, so an ongoing physical manual movement cannot be detected before the first corresponding HA event and a competing command may already have been sent. Context fields may be missing or non-distinguishing; a same-direction intervention or ambiguous final report may not be distinguishable from an internal movement. The 60-second window is not proof of origin and cannot guarantee correct classification of slow or delayed reports.
- While the timer runs, normal automatic movements, including lux shading and presence-away forced open, are suppressed only for the affected shutter. Party hold remains a higher-priority hold, not a movement. Astro morning open and evening close are exceptions to the manual block, but still obey auto-enabled, party, presence where applicable, availability, time windows and the once-per-day guard.
- After a manual movement at night, or when the timer expires outside the daytime window, normal automatic movements remain suppressed until that shutter's next individual morning Astro time, unless an accepted Astro action changes the gate as described below. This is the configured weekend morning time on weekends when present, otherwise the applicable morning sun anchor. Reaching that time ends the extra night suppression even if presence or party blocks the Astro movement; **a still-running timer remains active**. A missed Astro movement is not replayed later.
- Normal resumption for affected shutters also requires the sun state `above_horizon`. An individual morning time before sunrise therefore does not open the daytime gate. If usable sun state is missing, `unknown` or `unavailable`, normal resumption remains blocked; Astro eligibility is evaluated separately. This gate applies only after a manual intervention or an explicit manual block, not globally.
- Either Astro movement can bypass the block and clear that shutter's timer **only after a non-deduplicated Home Assistant service call succeeds**, provided no newer manual intervention occurred during the call. Even at the target, an eligible Astro action attempts a service call, subject to the same dispatch guards. Failure, unavailability, deduplication, the once-per-day guard or party/presence suppression does not clear the block. Service acceptance is not proof that the shutter physically reached its target.
- If a matching Astro decision is suppressed at dispatch, the coordinator does not fall through to a normal presence or lux action in that evaluation cycle.
- After an accepted Astro call outside `above_horizon`, an existing manual day/night gate is retained for that shutter: after evening Astro it waits for the next individual morning anchor; after morning Astro it waits for daylight. Thus clearing the timer does not cause uncontrolled normal catch-up movements at night. Without a prior manual gate, this additional restriction is not applied.
- During an outstanding expected movement, the last commanded target can temporarily serve as the position fallback for rule evaluation, including when the reported position has not caught up. Once the expectation ends or expires, the live position (or an unknown value) is used instead.
- Timer, night-suppression and expected-movement state are held only in RAM. A Home Assistant restart or integration reload loses them; they are not restored.

### Existing configuration migration

The default change includes a one-time, versioned config-entry migration. An effective stored value of `3600` seconds becomes `10800`, including an explicitly chosen `3600`. Options take precedence over entry data, and only the effective stored setting is changed; other values are preserved. A missing setting uses the new default. After migration, a user can set `3600` again and it will not be migrated on subsequent reloads or restarts. This is a config-entry schema migration, not a release version bump.

## Current status

Current implementation stage: M5 complete (runtime wiring, visibility, and service control implemented and validated locally).

Already implemented:

- B-001 Create integration skeleton
- B-002 Add Config Flow and Options Flow
- B-003 Define typed models
- B-004 Build normalization utilities
- B-005 Implement rule priority framework
- B-006 Build state snapshot layer
- B-007 Implement dispatcher with dedupe
- B-008 Manual block mechanics and event-based override detection
- B-009 Add diagnostics entities
- B-010 Terrace window protection was removed; no special terrace window rule remains
- B-011 Implement party rule (terrace evening down only)
- B-012 Implement astro open/close rules
- B-013 Implement presence gating and away forced-open set
- B-014 Implement lux shading for non-terrace shutters
- B-015 Implement reason-code decision logging
- B-016 Unit test coverage for engine behavior
- B-017 Pilot acceptance tests and M4 validation
- B-018 Pilot rollout package and evidence tracking
- B-019 Runtime coordinator wiring in Home Assistant lifecycle
- B-020 Real diagnostic sensor/switch entities in Home Assistant
- B-021 Runtime service registration and handlers
- B-022 Runtime smoke tests and documentation alignment

Next planned stage: pilot hardening and in-environment acceptance evidence.

## Requirements

- Home Assistant (current supported Core release)
- HACS installed (recommended installation path)
- Existing shutter cover entities in Home Assistant
- Existing helper/sensor entities for sun, presence, optional lux/temp/window signals

## Installation

### Via HACS (recommended)

1. Open HACS in Home Assistant.
2. Open Menu -> Custom repositories.
3. Add:
   - URL: https://github.com/andy9999htc/asc-lite
   - Category: Integration
4. Search for asc-lite and install.
5. Restart Home Assistant.

### Manual

```bash
cd /path/to/homeassistant/config/custom_components/
git clone https://github.com/andy9999htc/asc-lite.git asc_lite_temp
cp -r asc_lite_temp/custom_components/asc_lite ./
rm -rf asc_lite_temp
```

Restart Home Assistant.

## Configuration

1. Go to Settings -> Devices & Services -> Add Integration.
2. Search for ASC Lite.
3. Enter global settings in the first step:
   - Name
   - Sun entity ID
   - Presence entity ID
   - Auto-enabled helper entity ID
   - Party-mode helper entity ID
   - Optional: terrace window, outdoor temperature, lux WZ, lux EZ entity IDs
   - Global invert flag
  - Manual block duration in seconds (default: 10800; configurable globally, applied independently per shutter)
4. Paste per-cover JSON in the second step.

### Per-cover JSON format

Each cover object supports:

- cover_entity_id
- name
- scale (10 or 100)
- close_position (0..100, default 0)
- shading_position (0..100, default 35)
- morning_open_weekend_time (optional `HH:MM`, local time, used only on Saturday/Sunday)
- presence_managed (optional bool, default `false`; enables presence-away forced-open and presence-home morning-open blocker for that cover)
- azimuth_min
- azimuth_max
- elevation_min
- elevation_max
- min_temp_c
- lux_enter
- lux_exit
- hysteresis_enabled

Example:

```json
[
  {
    "cover_entity_id": "cover.rollladen_wohnzimmer",
    "name": "Wohnzimmer",
    "scale": 100,
    "close_position": 0,
    "shading_position": 35,
    "morning_open_weekend_time": "08:00",
    "presence_managed": false,
    "azimuth_min": 120,
    "azimuth_max": 260,
    "elevation_min": 10,
    "elevation_max": 65,
    "min_temp_c": 18,
    "lux_enter": 400,
    "lux_exit": 300,
    "hysteresis_enabled": true
  },
  {
    "cover_entity_id": "cover.rollladen_ez_mitte",
    "name": "EZ Mitte",
    "scale": 10,
    "close_position": 0,
    "shading_position": 40,
    "morning_open_weekend_time": "08:00",
    "presence_managed": false,
    "azimuth_min": 110,
    "azimuth_max": 255,
    "elevation_min": 8,
    "elevation_max": 60,
    "min_temp_c": 18,
    "lux_enter": 380,
    "lux_exit": 300,
    "hysteresis_enabled": true
  }
]
```

For kids/bedroom covers, set `presence_managed` to `true` and use `morning_open_weekend_time` (for example `09:00`) when you want a later weekend slot while still keeping the presence-home blocker.

## Testing

The project is developed test-first from the beginning:

- Unit tests in tests/ cover model validation and mixed-scale position conversion.
- Runtime smoke tests cover service registration, entity creation, and first live evaluation behavior.
- A standalone script allows local validation without a running Home Assistant instance.

### Unit tests (pytest)

Install test dependencies:

```bash
pip install -r requirements-dev.txt
```

Run all tests:

```bash
pytest -q
```

### Standalone local test script

Use standalone_asc_lite_test.py to validate config and conversion behavior from environment variables.

Quick start (PowerShell):

```powershell
python .\standalone_asc_lite_test.py
```

With custom environment variables:

```powershell
$env:ASC_NAME="ASC Lite Local"
$env:ASC_SUN_ENTITY_ID="sun.sun"
$env:ASC_PRESENCE_ENTITY_ID="binary_sensor.resident_home"
$env:ASC_AUTO_ENABLED_ENTITY_ID="input_boolean.asc_auto_enabled"
$env:ASC_PARTY_MODE_ENTITY_ID="input_boolean.asc_party_mode"
$env:ASC_INVERT_POSITIONS_GLOBAL="false"
$env:ASC_MANUAL_BLOCK_SECONDS="10800"
$env:ASC_NATIVE_SAMPLE="7"
$env:ASC_COVERS_JSON='[{"cover_entity_id":"cover.rollladen_ez_mitte","name":"EZ Mitte","scale":10,"azimuth_min":110,"azimuth_max":255,"elevation_min":8,"elevation_max":60,"min_temp_c":18,"lux_enter":380,"lux_exit":300,"hysteresis_enabled":true}]'

python .\standalone_asc_lite_test.py
```

Supported environment variables:

- ASC_NAME
- ASC_SUN_ENTITY_ID
- ASC_PRESENCE_ENTITY_ID
- ASC_AUTO_ENABLED_ENTITY_ID
- ASC_PARTY_MODE_ENTITY_ID
- ASC_OUTDOOR_TEMP_ENTITY_ID
- ASC_LUX_WZ_ENTITY_ID
- ASC_LUX_EZ_ENTITY_ID
- ASC_INVERT_POSITIONS_GLOBAL
- ASC_MANUAL_BLOCK_SECONDS
- ASC_NATIVE_SAMPLE
- ASC_COVERS_JSON

## Project docs

The MVP spec and implementation details are documented in:

- ASC_LITE_HA_HACS_PFLICHTENHEFT.md
- ASC_LITE_ENTITY_CONTRACT.md
- ASC_LITE_DECISION_TABLE.md
- ASC_LITE_MVP_TESTPLAN.md
- ASC_LITE_IMPLEMENTATION_BACKLOG.md

## Roadmap

Implementation order (summary):

1. M0 Skeleton + Config - completed
2. M1 Core decision engine - completed
3. M2 Dispatch + manual block behavior - completed
4. M3 MVP rule set - completed
5. M4 Stabilization + test completion - completed
6. M5 HA runtime wiring + visibility - completed

Current status: M0-M5 are complete; the project is ready for pilot hardening and runtime evidence capture.

See ASC_LITE_IMPLEMENTATION_BACKLOG.md for the full task breakdown and evidence trail.

## Known limitations (current phase)

- Runtime wiring is implemented and covered by local smoke tests, but final evidence still depends on long-running HA pilot observations.
- Manual-block state is memory-scoped and is not restored after a Home Assistant restart or integration reload.
- Event-based manual detection has the timing and ambiguity limits described above; HA service acceptance does not confirm physical arrival.
- Weather/safety expansions and advanced external triggers remain outside MVP scope.
- README reflects the current architecture and backlog status after M5 completion.

## Contributing

Contributions are welcome. Please open an issue or submit a pull request.

## License

MIT
