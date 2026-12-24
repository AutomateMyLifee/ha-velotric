# Code Review — v0.3.13 + ebc27ff (2026-12-23)

**Scope:** Regression check for v0.3.12/v0.3.13 changes, HA best-practices comparison.
**State reviewed:** HEAD `ebc27ff` (untagged), tag `v0.3.13` at `d8d9b2d`.
**No code edits made.**

---

## CRITICAL — Will crash on next HA restart

### C1. sensor.py: `Optional[datetime]` annotation causes NameError at import

**File:** `custom_components/velotric/sensor.py` line 439
**Severity:** HIGH — entire sensor platform fails to load

sensor.py does **not** have `from __future__ import annotations` (confirmed: no match in file, and `head -10` shows no such import). The v0.3.13 fix changed the return type of `_calculate_charge_complete` from `Optional[str]` to `Optional[datetime]`:

```python
def _calculate_charge_complete(self) -> Optional[datetime]:   # line 439
    ...
    from datetime import datetime, timedelta                   # line 444 (inside body)
    return dt_util.now() + timedelta(minutes=minutes)
```

Without `from __future__ import annotations`, Python evaluates type hints **at function-definition time** (i.e., when the class body executes at module import). `datetime` is not in module scope — it's only imported inside the function body, which hasn't run yet. Result:

```
NameError: name 'datetime' is not defined
```

This crashes the entire sensor platform load. The integration will show "Failed to setup" and **no sensors will appear**.

**Why it wasn't caught:** `py_compile` only checks syntax, not name resolution. The user is still running v0.3.12 (where the annotation was `Optional[str]`), so the bug hasn't triggered yet.

**Fix (pick one):**
- **(A)** Add `from __future__ import annotations` as the first import in sensor.py (matches config_flow.py pattern, makes all annotations lazy strings). **Recommended.**
- **(B)** Move `from datetime import datetime, timedelta` to module-level imports.
- **(C)** Change the annotation to `Optional[Any]` or remove it.

---

## HIGH — Version/packaging

### H1. manifest.json version stuck at 0.3.12

**File:** `custom_components/velotric/manifest.json` line 23
**Severity:** HIGH — HA update tracking broken

The v0.3.13 commit (`d8d9b2d`) fixed 3 regressions but **never bumped the manifest**. It still reads `"version": "0.3.12"`. The release zip built at `d8d9b2d` and tagged `v0.3.13` contains a manifest saying 0.3.12.

HA uses `manifest.json` version for:
- Update notifications (comparing installed vs. available)
- The "Installed version" field in the integration UI
- HACS version tracking

Users who install the v0.3.13 zip will see version 0.3.12 in the UI. A subsequent v0.3.14 release will appear as a "downgrade" or no-update.

**Fix:** Bump manifest to `"0.3.13"` (or `"0.3.14"` if you want the timeout fix to be a separate release). Rebuild the release zip.

---

## MEDIUM — Reliability / design

### M1. config_flow.py calls private `coordinator._async_setup()`

**File:** `custom_components/velotric/config_flow.py` line 304
**Severity:** MEDIUM — fragile coupling, potential race

```python
await asyncio.wait_for(coordinator._async_setup(), timeout=90.0)
```

`_async_setup()` is a private method (underscore prefix). It's designed for internal coordinator use. Calling it from config_flow:

1. **Breaks encapsulation** — if the coordinator's setup logic changes, config_flow silently breaks.
2. **Race condition** — `_async_setup()` creates a **new** `VelotricBLEClient` each time and disconnects the old one. If the coordinator's regular poll (every 60s) is mid-`_async_setup()` when the user opens the riding settings page, two setup calls run concurrently. The second call disconnects the client the first one just created. The `_io_lock` in ble_client serializes frame traffic but doesn't protect the setup sequence.
3. **90s vs 15s timeout mismatch** — the coordinator's `_async_update_data` uses a 15s timeout for `_async_setup()`. The config_flow uses 90s. If the coordinator is retrying with 15s timeouts while config_flow waits 90s, the coordinator may mark the bike offline between retries.

**Recommendation:** Add a public `async_connect(timeout: float = 15.0) -> bool` method to the coordinator that wraps `_async_setup()` with proper locking. Have config_flow call that instead.

### M2. No lock on `_async_setup()` concurrent calls

**File:** `custom_components/velotric/coordinator.py` line 250
**Severity:** MEDIUM — race condition under load

`_async_setup()` has no mutex. Two concurrent calls (e.g., from config_flow and the poll cycle) will:
1. Both disconnect the existing client
2. Both create new `VelotricBLEClient` instances
3. One client becomes orphaned (connected but never used)

The orphaned client holds a BLE connection open, wasting resources and potentially confusing `bluetooth_manager`.

**Recommendation:** Add an `asyncio.Lock` around `_async_setup()`, or use a flag to prevent concurrent setup.

### M3. const.py: duplicate constant definitions

**File:** `custom_components/velotric/const.py`
**Severity:** MEDIUM — confusing, maintenance risk

Multiple constants are defined **twice** in the same file:

| Constant | First definition | Second definition |
|----------|-----------------|-------------------|
| `CONF_MAC` | line 10 | line 362 |
| `CONF_QR_CODE` | line 11 | line 363 |
| `CONF_POLL_INTERVAL` | line 12 | line 364 |
| `CONF_VOLTAGE_SCALING` | line 13 | line 365 |
| `CONF_CHARGING_CURVE` | line 14 | line 366 |
| `CONF_IDLE_CURVE` | line 15 | line 367 |
| `CONF_CURVE_PRESET` | line 16 | line 368 |
| `CONF_OFFLINE_TIMEOUT` | line 17 | line 94, 369 |
| `CONF_BATTERY_DATA_SOURCE` | line 18 | line 370 |
| `DEFAULT_POLL_INTERVAL` | line 23 | line 373 |
| `DEFAULT_VOLTAGE_SCALING` | line 24 | line 374 |
| `DEFAULT_CURVE_PRESET` | line 25 | line 375 |
| `DEFAULT_OFFLINE_TIMEOUT` | line 26 | line 95, 376 |
| `DEFAULT_BATTERY_DATA_SOURCE` | line 27 | line 377 |

Python silently reassigns — the last definition wins. Since values are identical, this is currently harmless. But if someone edits one copy and not the other, the behavior becomes unpredictable.

**Not a regression** — pre-existing. But worth cleaning up.

---

## LOW — Code quality

### L1. services.yaml: `translation_key: query_type` has no translation

**File:** `custom_components/velotric/services.yaml` line 22
**Severity:** LOW — missing UI label

The `send_query` service declares `translation_key: query_type` on its `query_type` field, but `translations/en.json` has an empty `services` section (`{}`). HA will fall back to the raw field name. Not a crash, but the service form won't have a proper description.

**Not a regression** — pre-existing.

### L2. ble_client.py: bare `except:` in parse_firmware_response

**File:** `custom_components/velotric/ble_client.py` line 456
**Severity:** LOW — catches SystemExit/KeyboardInterrupt

```python
except:
    return {'raw': frame.payload.hex()}
```

Should be `except Exception:`. A bare `except:` catches `SystemExit`, `KeyboardInterrupt`, and `GeneratorExit`, which can mask shutdown issues.

**Not a regression** — pre-existing.

### L3. const.py: `CONFIG_KEYS` is dead code

**File:** `custom_components/velotric/const.py` lines 380-385
**Severity:** LOW — unused

`CONFIG_KEYS` is defined but never imported or referenced anywhere. Remove it.

**Not a regression** — pre-existing.

---

## HA Best Practices Comparison

| Practice | Status | Notes |
|----------|--------|-------|
| Config flow with VERSION + unique_id | ✅ | `VERSION = 3`, `async_set_unique_id`, `_abort_if_unique_id_configured` |
| DataUpdateCoordinator pattern | ✅ | Proper `DataUpdateCoordinator` subclass with stale-data fallback |
| Entity platforms split | ✅ | sensor.py, switch.py, select.py |
| Service register/unregister lifecycle | ✅ | Register once, unregister on last entry unload |
| Device info with identifiers | ✅ | `identifiers={(DOMAIN, mac)}`, connections, manufacturer/model |
| Entity naming | ✅ | `_attr_has_entity_name = True`, `_attr_translation_key` |
| Error handling | ✅ | `HomeAssistantError` for connection errors, proper logging |
| `from __future__ import annotations` | ⚠️ | Present in config_flow.py, **missing in sensor.py** (causes C1) |
| Manifest version tracking | ⚠️ | Stuck at 0.3.12 (see H1) |
| Service translations | ⚠️ | `translation_key` referenced but no translation entries (see L1) |
| No private method access from outside | ⚠️ | config_flow calls `coordinator._async_setup()` (see M1) |
| BLE connection via bluetooth_manager | ✅ | Uses `bluetooth.async_ble_device_from_address` + `bleak_retry_connector` |
| Traffic serialization | ✅ | `_io_lock` prevents ack-eating race (v0.3.10 fix) |
| Config entry migration | ✅ | `async_migrate_entry` with version guards |
| Diagnostics support | ❌ | No `async_get_config_diagnostics()` — nice-to-have, not required |
| Repairs flow | ❌ | No repairs flow — nice-to-have, not required |

---

## Regression Summary (v0.3.12 → v0.3.13 → ebc27ff)

| Change | Regression? | Status |
|--------|-------------|--------|
| services.yaml prefix removal | Fixed in v0.3.13 | ✅ Clean |
| charge_time_complete datetime return | **Introduced C1** | ⚠️ NameError on next restart |
| charge_time_complete state_class skip | Clean | ✅ Correct |
| bike config_flow connection attempt | Clean | ✅ Works |
| 90s timeout (ebc27ff) | Clean | ✅ Works, but see M1/M2 |
| manifest version bump | **Never done** | ⚠️ See H1 |

---

## Recommended Actions (priority order)

1. **Fix C1 immediately** — add `from __future__ import annotations` to sensor.py. Without this, v0.3.13 will crash on deploy.
2. **Fix H1** — bump manifest.json to 0.3.13 (or 0.3.14), rebuild release zip.
3. **Address M1/M2** — add a public `async_connect()` method with locking to coordinator. Can defer to next release.
4. **Clean up M3** — deduplicate const.py definitions. Can defer.
5. **L1-L3** — low priority, batch into a cleanup release.

---

## Resolution — v0.3.14 (2026-12-23)

All findings addressed (tag `v0.3.14`):

| ID | Fix |
|----|-----|
| C1 | `from __future__ import annotations` added to sensor.py — `Optional[datetime]` annotation no longer evaluated at import |
| H1 | manifest.json bumped 0.3.12 → 0.3.14; release zip rebuilt from the tagged commit |
| M1 | New public `coordinator.async_connect(timeout)` entry point; config_flow (90s) and `__init__.async_setup_entry` (default) now use it instead of `_async_setup()` |
| M2 | `_setup_lock` (asyncio.Lock) serializes setup; `async_connect` timeout covers lock wait plus setup, so a stuck peer can't hang the poll cycle indefinitely |
| M3 | Duplicate CONF_*/DEFAULT_* block and duplicate offline-detection block removed from const.py (first definitions kept; values identical) |
| L1 | translations/en.json: added `services` section (force_update, send_query + field) and `selector.query_type.options` for the 7 query types |
| L2 | `except:` → `except Exception:` in `ble_client.parse_firmware_response` |
| L3 | Dead `CONFIG_KEYS` list removed from const.py |

**Additional fix found during verification:** `send_query` service handler no longer raises
`AttributeError` when `coord.ble_client` is None (bike offline) — it skips that bike with a
debug log instead.

Verified: `py_compile` clean on all modules; manifest/en.json parse clean; services.yaml keys
unprefixed; const.py imports clean with zero duplicate top-level names; all const values
unchanged (DOMAIN, CONF_OFFLINE_TIMEOUT, DEFAULT_CHARGE_CURRENT_A, etc.).