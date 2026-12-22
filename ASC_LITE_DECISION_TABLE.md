# ASC-lite MVP Decision Table

Status: **Current working-tree behavior.** The manual override, Astro and day/night behavior below is implemented; historical releases do not necessarily implement this table. Device reporting and service acceptance have the limits described below.

## 1) Priority Order

Use this order for every evaluation cycle, subject to the explicit manual-block exception for Astro:

1. Safety (future v1.1+)
2. Party mode suppression
3. Manual block and night/day suppression for normal movements (not Astro)
4. Astro open/close, subject to the presence-home morning blocker
5. Presence-away forced open for configured covers
6. Lux shading transitions
7. No matching decision / position fallback

## 2) Rule Matrix

| Rule ID | Trigger | Preconditions | Blockers | Action | Reason code | Priority |
| --- | --- | --- | --- | --- | --- | --- |
| R-PARTY-001 | party mode is truthy (`on/open/true`) | cover is terrace cover | none | Hold terrace at current position (suppresses following terrace rules in that cycle) | `PARTY_MODE` | 2 |
| R-MAN-001 | Recognizable external cover state change or directly addressed cover service call | Not attributable to an expected internal movement or own service call | none | Start or restart this shutter's manual timer | `MANUAL_BLOCK_ACTIVE` | 3 |
| R-MAN-002 | Manual timer active, or applicable night/day gate closed | Normal movement, including `R-LUX-001`, `R-LUX-002` and `R-PRES-002` | none | Suppress dispatch for this shutter; Astro is exempt | `MANUAL_BLOCK_ACTIVE` for timer, `MANUAL_NIGHT_BLOCK` for night/day gate | 3 |
| R-PRES-002 | presence in `{away, off, absent}` | shutter has `presence_managed=true` | matching Astro rule, manual timer and applicable night/day gate | Open even if normal morning open is not configured | `PRESENCE_AWAY_FORCED_OPEN` | 5 |
| R-ASTRO-001 | current time in sunset window | auto enabled | terrace party hold, cover unavailable, once/day guard, dispatch deduplication | Move to configured close position; clear manual timer only after accepted HA service call without a newer manual intervention | `ASTRO_EVENING_CLOSE` | 4 |
| R-ASTRO-002 | current time in morning-open window (weekend fixed time if configured, otherwise morning sun window) | auto enabled | presence=home for covers with `presence_managed=true`, terrace party hold, cover unavailable, once/day guard, dispatch deduplication | Move to open position (100); clear manual timer only after accepted HA service call without a newer manual intervention | `ASTRO_MORNING_OPEN` | 4 |
| R-LUX-001 | lux >= enter threshold | sun in azimuth/elevation range, temp gate pass, shutter is not terrace | manual timer, applicable night/day gate, configured temperature unavailable or invalid | Move to shading position | `LUX_SHADING_IN` | 6 |
| R-LUX-002 | lux <= exit threshold, sun outside its range, or temperature below minimum, while currently shaded | shutter is not terrace | manual timer, applicable night/day gate, configured temperature unavailable or invalid | Return to day/open profile | `LUX_SHADING_OUT` | 6 |

## 2.1) Manual Detection and Timer

- The global default duration is `10800` seconds; timer and override state are independent per shutter. A further detected external movement restarts that shutter's timer. Explicit `set_manual_block` uses its optional duration or the configured duration; `clear_manual_block` clears that shutter's timer and additional manual suppression state, but does not stop an already dispatched movement.
- Detect changes from Home Assistant state events when reported, including a `current_position` change while the cover state remains `open`. Also observe external open, close, stop and position service calls directly addressed to configured cover entity IDs; area, device and group targets are not reliably resolved. Initial, unknown/unavailable and unrelated attribute-only changes do not by themselves establish a manual movement.
- Track each ASC dispatch as an expected internal movement for **60 seconds** from dispatch, comparing state reports with start, target and direction; a state context with a user ID is treated as external. Own service-call contexts are excluded separately. A report inside the window is not automatically internal; unexpected or late reports can be classified as external and logged. This window is separate from the 30-second dispatch deduplication interval.
- If a device sends only a final position, an ongoing physical manual movement cannot be detected before the first corresponding HA event; another command may already have been sent. Missing or non-distinguishing context and same-direction intervention make origin classification inherently ambiguous. Delays beyond 60 seconds can also lead to an internal report being classified as external.
- The one-time versioned config-entry migration changes the **effective** stored `3600` to `10800`, even if `3600` was explicitly selected. Options override data; other values are retained and an absent setting uses the new default. A later user choice of `3600` is not migrated again. This changes the config-entry schema, not the release version.
- Manual timer, night suppression and expected internal movement state are RAM-only and are lost on Home Assistant restart or integration reload.

## 2.2) Night Suppression and Astro Override

- After a manual night movement, or a timer expiry outside the daytime window, normal movements are suppressed for the affected shutter until its next individual morning Astro time, unless an accepted Astro action changes the gate as described below. The anchor is the configured weekend fixed time on weekends when present, otherwise its applicable morning sun anchor. Repeated reports of the same night movement do not move this release to the following day.
- Reaching that time clears the additional night suppression even if Astro is blocked by presence or party. It does **not** clear a timer that is still running. Missed Astro actions are not replayed after the window.
- Normal resumption also requires the sun state `above_horizon`; a morning anchor before sunrise is not sufficient. Missing, `unknown` or `unavailable` sun data keeps this daytime gate closed for affected shutters. This gate exists only following a manual intervention or explicit manual block; it is not a global nighttime restriction. Astro windows and their prerequisites remain separate.
- Both Astro rules bypass the manual timer and night/day gate, but retain their own auto-enabled, time-window, party, presence, availability, once-per-day and dispatch constraints. A non-deduplicated HA service call that succeeds clears the affected shutter's manual timer only if no newer manual intervention occurred during the call. An eligible Astro action attempts the service even at the target, subject to dispatch guards. Failure, unavailability, deduplication, a once-per-day guard or party/presence suppression does not clear the block. HA service success means acceptance, not physical arrival.
- A matching Astro decision suppressed at dispatch does not fall through to presence or lux in the same evaluation cycle.
- If a manual day/night gate existed and Astro succeeds outside `above_horizon`, the gate remains for that shutter: evening Astro waits for the next individual morning anchor, while morning Astro waits for daylight. This prevents immediate normal nighttime catch-up after an evening Astro clear without changing unaffected covers.
- While an expected movement remains outstanding, the last commanded target can temporarily replace a stale or missing live position for rule evaluation. Once the expectation ends or times out, the live position or unknown value is used.

## 3) Time Window Guard

| Guard | Definition |
| --- | --- |
| Morning up allowed (`R-ASTRO-002`) | Weekdays: `current_datetime` in `[sun.next_dawn, sun.next_dawn + 10 minutes]`, falling back to `next_rising` and correcting the anchor when HA already points to tomorrow. Weekends: if cover has `morning_open_weekend_time`, use `[fixed_time, fixed_time + 10 minutes]` in local time. |
| Evening down allowed (`R-ASTRO-001`) | `current_datetime` in `[sun.next_dusk, sun.next_dusk + 10 minutes]`, falling back to `next_setting` and correcting the anchor when HA already points to tomorrow. |
| Outside window | astro rule does not match in that cycle |

## 3.1) Astro Once-Per-Day Guard

Runtime applies an additional suppression guard per cover and astro rule:

- Key: `(cover_id, rule_id)` for `R-ASTRO-001` and `R-ASTRO-002`
- Scope: current local calendar day
- Behavior: if already executed today, decision is suppressed with reason code `ASTRO_ALREADY_EXECUTED_TODAY`

## 4) Per-Shutter Shading Config (MVP)

Die Shading-Policy wird nicht gruppenbasiert modelliert. Jeder Shutter hat seine eigenen Werte fuer:

- `azimuth_min`, `azimuth_max`
- `elevation_min` / `elevation_max`
- `min_temp_c`
- `lux_enter`
- `lux_exit`
- `hysteresis_enabled` (bool)

| Shutter | Azimuth | Elevation | Min Temp | Enter lux | Exit lux |
| --- | --- | --- | --- | --- | --- |
| configurable per shutter | configurable per shutter | configurable per shutter | configurable per shutter | configurable per shutter | configurable per shutter |

Note:
- A configured temperature sensor must report a valid finite value for either lux shading transition. Missing, unknown, unavailable or invalid values pause both transitions, without stopping an already dispatched movement. Normal evaluation resumes on the next cycle with a valid reading; other rules remain independent. If no temperature sensor is configured, the temperature gate is disabled.
- Diese Werte sind Initialwerte aus der FHEM-ASC-Logik und werden in der Pilotphase per Shutter konkretisiert.
- Gruppenlogik ist im MVP nicht erforderlich und bewusst nicht Teil der Implementierung.

## 5) Conflict Resolution

| Conflict | Winner |
| --- | --- |
| Party mode vs terrace rules | Party rule wins by priority and keeps current terrace position |
| Party mode vs non-terrace rules | No suppression |
| Manual block vs normal movements, including shading and presence-away forced open | Manual timer and applicable night/day gate suppress normal movements for the affected shutter |
| Manual block vs Astro morning open or evening down | Astro bypasses manual suppression; an accepted non-deduplicated HA service call clears the timer if no newer manual intervention occurred, while the applicable day/night gate can remain |
| Morning anchor vs blocked Astro | Night suppression ends at the individual anchor even if Astro is blocked; an unexpired manual timer remains |
| Evening Astro after manual intervention vs normal nighttime movement | Astro clears the timer after acceptance, but the affected shutter's night gate remains until its next morning anchor and daylight |
| Astro evening close vs presence-away forced open | Matching Astro decision takes precedence |
| Terrace window open vs evening close | No special terrace window rule remains; standard evening close behavior applies.
| Presence action vs lux action in same cycle | Presence action first, lux re-evaluates next cycle |

## 6) Decision Logging Contract

Each attempted decision should emit:

- shutter
- trigger
- evaluated_rule_id
- result (`executed`, `suppressed`, `skipped`)
- reason_code
- target_position (if executed)

## 7) Open Questions Before Coding

| Question | Current assumption |
| --- | --- |
| Should party mode suppress morning opens too? | currently yes for terrace due `R-PARTY-001` precedence/hold behavior |
| Should presence away force close outside time window? | no for MVP |
| Should lux shading run when presence is away? | yes, unless explicitly disabled per shutter |
| Should terrace participate in lux shading? | no |
| Should entity IDs be hardcoded? | no, config-driven only |
| Does auto_enabled=off suppress all auto actions? | yes, including astro/shading/presence rules |
| Does manual block suppress Astro actions? | no; both Astro rules bypass it, subject to their own blockers; an accepted service clears the timer if no newer intervention occurred, and an applicable day/night gate can remain |
| Do we need privacy positions in MVP? | no (v1.1) |

