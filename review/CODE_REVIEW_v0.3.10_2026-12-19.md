# Code Review — ha-velotric v0.3.10

**Date:** 2026-12-19
**Version reviewed:** v0.3.10 (commit `230a5b3`)
**Scope:** all 11 files — `const.py`, `ble_client.py`, `coordinator.py`, `__init__.py`, `config_flow.py`, `sensor.py`, `select.py`, `switch.py`, `manifest.json`, `services.yaml`, `translations/en.json`
**Baseline:** integration runs clean and produces correct sensor/control values. All findings below are latent, silent-failure, or drift-class issues — none breaks the current working setup.

---

## HIGH — silent wrong behavior

### 1. Custom curves saved via the Options form are never applied
- **Where:** `config_flow.py:191–207` (`async_step_general`), `config_flow.py:532, 556–561` (`curve_to_json` schema defaults), `coordinator.py:136, 143` (`_update_curves`)
- **Issue:** the options flow validates curve JSON but stores the raw *string* into options; schema defaults are strings too. `_update_curves` requires `isinstance(custom, list)` — strings are silently dropped and the bike keeps using the default curve, even though the UI shows the edited curve as saved.
- **Fix:** parse strings in `_update_curves` (`json.loads` with try/except), or convert to list at save time.

### 2. Calibration is a silent no-op on string curves
- **Where:** `config_flow.py:238–252`, `config_flow.py:458–466` (`_adjust_curve_at_voltage`)
- **Issue:** same root cause as #1. `current_curve` pulled from options is a string; the `isinstance(p, (list, tuple))` point filter at L464 drops every element → `valid_curve` empty → curve returned unchanged (L465–466) → the same string is saved back. Debug logs report the *character count* as "points" (L244, L247).
- **Fix:** fixing #1 fixes this; also normalize the curve to a list before adjusting.

### 3. `charge_current_max_ma` can never be anything but 2170
- **Where:** `ble_client.py:400–404`, persisted at `coordinator.py:995–1012`
- **Issue:** the "scan" searches for the byte pair `0x08 0x7a` (=2170) and defaults to 2170 — a tautology. The coordinator persists that into `CONF_CHARGE_CURRENT_A`, so the charge-time model is locked to 2.17A unless hand-edited.
- **Fix:** if 2.17A is the fixed truth, fine — but either parse the real field offset or delete the misleading scan.

---

## MEDIUM — edge cases and lifecycle

### 4. Services: registered per setup, never unregistered, multi-bike overwrite
- **Where:** `__init__.py:60–61`, `services.yaml`
- **Issue:** `async_register` runs on every setup. With two bike entries the second registration *replaces* the first handler — `velotric.send_query`/`force_update` then only reach the last bike. After unload, stale handlers point at a dead coordinator (`query()` degrades to `[]`, but `force_update` refreshes a dead object). `services.yaml` documents `entity_id` for `force_update` but `handle_force_update` ignores it and always does a full refresh.
- **Fix:** register once or per-entry namespaced; unregister on unload; honor or drop the documented field.

### 5. v2→v3 migration clobbers explicit choices
- **Where:** `__init__.py` `async_migrate_entry`
- **Issue:** unconditionally sets `CONF_SET_TIME=True` and `CONF_BATTERY_DATA_SOURCE="reported"`. A user who explicitly chose curve mode or disabled time-sync on v2 gets silently overwritten.
- **Fix:** setdefault semantics.

### 6. Ride-tuning form can zero out the bike's tuning
- **Where:** `config_flow.py` bike step (~L295)
- **Issue:** cached tuning is used if non-empty, else fetched. If the fetch fails *and* cache is empty → `entries={}` → all sliders default to 0 → submitting writes 0 to all four modes (`async_set_ride_tuning_entry` writes unconditionally).
- **Fix:** warn or block submit when tuning is unavailable, or force a re-fetch.

### 7. Auth verdict is logged but never enforced
- **Where:** `ble_client.py` `run_auth_sequence` (~L255–285)
- **Issue:** always returns True; a challenge rejection (payload `0x01`) is only logged, and the failure surfaces later as "no valid responses this poll" — confusing root cause.
- **Fix:** at minimum warn on verdict `01`.

---

## LOW — one-liners

- `ble_client.py:124` — fallback references `AUTH_FRAMES`, which is never imported there (only `AUTH_FRAMES_BASE`, L24). Latent NameError, masked because the coordinator always passes `auth_frames=` explicitly.
- `ble_client.py:415` — `elif len(data) >= 16` unreachable (preceding `>= 15` catches everything).
- `ble_client.py:189–192` — `QueueFull` branch dead (queue is unbounded, L117).
- `ble_client.py:187` — `create_task` without keeping a reference; notification-callback exceptions are swallowed.
- `const.py` — 14 duplicate constant definitions (e.g. `CONF_OFFLINE_TIMEOUT` ×3); `CONFIG_KEYS` (L367) defined but used nowhere.
- `coordinator.py:130` — preset fallback `"velotric_discover2"` doesn't exist in `CURVE_PRESETS` (only `"velotric_default"`); harmless today since both resolve to `DEFAULT_CHARGING_CURVE`, but stale.
- `coordinator.py:88` — `_idle_curve: List[List[float]] = {}` — dict under a List annotation.
- `coordinator.py:27` — unused import `estimate_soc_from_voltage` (ble_client uses it internally; coordinator has its own `_estimate_soc`).
- `_build_state_from_last` omits `raw_status_frame` that `_build_state` sets — latent KeyError for any future direct-index consumer (today's `_safe_get` users are safe).
- `select.py:53` — comment claims 6 assist levels incl. Turbo; `ASSIST_MODE_LABELS` (`const.py:270`) has 5, no Turbo. Stale comment or missing option — needs a decision.
- `services.yaml` — selector lists 5 of 7 query types (`status`, `ride_tuning` missing); `query()` degrades gracefully, so it's a UX gap.
- `sensor.py:151/212/394` — raw `"battery_data_source"` strings instead of the constant; also calls the coordinator's private `_estimate_soc`.
- `sensor.py:553` — firmware labels map `bms`→"Battery", `manager`→"Other"; earlier stated preference was BMS / Firmware Manager. Intentional?
- `sensor.py` charge-complete attribute uses `datetime.now()` instead of `dt_util.now()` — TZ-drift risk.
- `config_flow.py` — dead `else` in the QR check; mph↔km/h rounding can cause spurious speed-limit writes.

---

## What's solid

- Poll loop returns stale data on failure and only marks disconnected on total failure.
- Response queue is drained before every send (the v0.3.10 fix).
- BLE discovery callback is properly unsubscribed on shutdown.
- a4/a6/a7 and a0/a2/a3 handshakes match the app captures.
- `_safe_get` guards all entity reads; `select.py`/`switch.py` guard `coordinator.data is None`.
- `translations/en.json` parses clean.

## Suggested fix order

1. **#1 + #2** — one `json.loads` in `_update_curves` makes Options-form curves and calibration actually take effect.
2. **#4** — if/when running two bikes.
3. **#5–#7** — small cleanups.
