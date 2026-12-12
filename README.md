# ULTRALOQ Cloud

Home Assistant custom integration for the [ULTRALOQ Air](https://air.ultraloq.com/) cloud API (`https://air.ultraloq.com/api/`).

It manages users and lock access, records activity, and can queue lock, unlock, and work-mode commands through the cloud. When a lock is already in Home Assistant through Matter, the cloud entities are added to that device.

Tested against Home Assistant 2026.10 (the `2025.1` APIs this integration uses are still the current ones: config entries with `runtime_data`, `SupportsResponse`, and a logbook description module).

## Install

### HACS

1. In HACS, open the three-dot menu and choose **Custom repositories**.
2. Add `https://github.com/austinv900/ha-ultraloq-cloud` as an **Integration**.
3. Install **ULTRALOQ Cloud** and restart Home Assistant.

The repository layout is the usual HACS one: `custom_components/ultraloq_cloud/` plus `hacs.json`.

### Manual

Copy `custom_components/ultraloq_cloud` into your Home Assistant `config/custom_components/` folder, then restart.

## Setup

1. In ULTRALOQ Air, turn **two-factor authentication off** for the account this integration will use. The cloud has no refresh token. With 2FA on, a new login needs an email code and a Google reCAPTCHA check that Home Assistant cannot complete. With 2FA off, `POST /api/login` returns a 7-day token directly (`user.2fa` is `0`).
2. In Home Assistant: **Settings → Devices & services → Add integration → ULTRALOQ Cloud**.
3. Enter the account email and password.

The password is stored in the config entry so Home Assistant can sign in again before the token's `exp`, and again when the cloud returns token errors `20011`, `21022`, `101`, or `502`. There is no refresh endpoint. If a later login says 2FA is on, the integration starts a reauthentication flow and tells you to turn 2FA off.

Options (on the integration) set the poll interval from 30 to 600 seconds. The default is 60. They also control Matter linking, described below. The default is to link by serial number.

## Matter lock devices

If a cloud lock's serial number matches a Matter device (`matter` / `serial_<serial>`), or another device that has the same `serial_number` and a lock entity, the last-activity, last-user, online, work-mode, and cloud-battery entities are registered on that existing device. The integration does not create a second device for the same serial. Matter keeps the device name and manufacturer, and entity names follow it (`Garage Door Last user`, `sensor.garage_door_last_user`). Locks with no match, including older U-Bolt-Pro-WiFi units, keep their own device, named after the lock.

v1.1.0 registered those entities on a device named after the account email, which produced ids such as `sensor.austin_vandersluis_club_last_user`. On the next start, ids that still begin with that account slug are renamed to `<device slug>_<key>` when the user has not set a custom name and the target id is free. A custom name, an entity id you already changed, and the account-level user-count sensor are left as they are. Unique ids are not changed, so history stays with the entity.

Activity events then use the Matter lock's `entity_id`, so the logbook line shows on that lock. `activity_entity_id` is still the cloud last-activity sensor.

Turn **Link locks by serial number** off to keep every lock on its own device. Each lock also has an optional entity picker that forces a specific lock entity. That choice is used even when automatic linking is off.

**Create cloud lock entities for Matter-linked locks** is off. Matter already has the lock. Turn it on only if you also want a cloud lock entity on that same device. Locks with no Matter counterpart always get a cloud lock entity.

## Lock control

`ultraloq_cloud.lock`, `ultraloq_cloud.unlock`, and `ultraloq_cloud.set_work_mode` talk to the cloud. Target a lock with `device_uuid`, `device_id`, or `entity_id` (a cloud entity or the linked Matter lock). `code` 200 only means the cloud queued the command. In a live test the bolt moved about two minutes later, and sending the command again stacked extra commands. This integration does not retry. The same command for the same lock is ignored for 60 seconds unless `force: true`. The response is `{accepted, confirmed, final_state}`: `confirmed` is true only when a status read already shows the new state, which often it does not yet.

While a lock or unlock is still pending, the cloud lock entity shows locking or unlocking. A **Cloud work mode** select is on every lock, including Matter-linked ones. The options come from that lock's `allow_workmodel` list on `device/page` (`0` Normal, `1` Passage, `2` Lockout), not from a table of model names. A Bolt-Pro payload lists `[0, 2]`, so the select shows Normal and Lockout. A Latch5 Pro that reports `[0, 1, 2]` shows Normal, Passage, and Lockout. If the field is missing, all three are offered. `set_work_mode` uses `device/lock/command/worktype`, which is described by the web app and was not captured live; a rejection comes back as a service error.

**Write cloud user to Matter lock changed_by** is on by default. Matter's own `changed_by` is only a source such as Manual, Keypad, or Unknown. When a new cloud activity row is a lock or unlock, the Matter lock's current state is already that same state, and the Matter entity's `last_changed` is within about five minutes of the cloud event time, the integration sets `changed_by` to `Name (method)` (for example `Roman Carr (pin)`). The state and every other attribute stay as they are. If the state does not match, or the timestamps are farther apart, it does nothing. Matter overwrites the attribute the next time it writes the lock; this is a cosmetic overlay, not a second source of truth. The last-user sensor and the logbook line still carry the name either way. Turn the option off to leave Matter's attribute alone.

Commands fired here also emit `ultraloq_cloud_activity` with `method: api`.

```yaml
action: ultraloq_cloud.unlock
data:
  device_uuid: "0C:7F:ED:10:A8:C1"
response_variable: ultraloq_unlock
```

```yaml
action: ultraloq_cloud.set_work_mode
data:
  entity_id: lock.front_door
  mode: passage
```

## Entities

Locks with no Matter counterpart get a cloud `lock` entity. Matter-linked locks do not, unless **Create cloud lock entities for Matter-linked locks** is on.

| Entity | Where | State | Extra |
|---|---|---|---|
| Last activity | one per lock | last action: `unlock`, `lock`, `disconnect`, `door_olt`, or another topic tail | `user_name`, `user_id`, `method`, `timestamp`, `topic`, `access_type` |
| Last user | one per lock | name of the person, when the cloud named one | `action`, `method`, `timestamp` |
| Battery | one per lock | `high`, `medium`, `low`, `alert`, `halt` | `battery_code` (`3` high … `-1` halt). This is not a percentage. Disabled by default when the lock is linked to Matter, which already has a battery entity. |
| Online | one per lock | on when the cloud reports the lock online | connectivity device class |
| User count | one per account, diagnostic | number of users | on the account device |

PINs and key-card numbers are never written to entity state or attributes. `list_locks` also includes the cloud's reported bolt state (`reported_state`) as data only. That value is not a lock entity and this integration will not change it. Codes `-1` and `-2` are labeled `transitional` because the Air UI and its formatter disagree about which is locking and which is unlocking.

The first poll records the latest activity so the sensors have a value, and it does **not** fire events for that history. See [Activity](#activity).

## Services

Every service takes `config_entry_id` (the ULTRALOQ Cloud config entry). `list_users`, `list_locks`, and `get_logs` always return a response. The other services return a response when the caller sets `return_response` (automations: `response_variable`).

A successful write means the **cloud accepted** it (`code` 200). The lock applies user and PIN changes later. An offline lock may not have them yet. The response includes `cloud_confirmed` after one follow-up read, and a `note` that says the same thing. This integration does not retry the write.

`user_id` and lock ids come from `list_users` and `list_locks`. Lock ids look like `0C:7F:ED:15:AA:71`.

Access types are `normal` (always), `temporary` (a lock-local date window, days, and an optional use limit), and `admin` (the cloud forces app, remote, and notification access on). Temporary access forces remote access off. Days are `0` Sunday through `6` Saturday. Times are lock-local. Send dates as `YYYY-MM-DD` and daily times as `HH:MM`. Do not convert them to another time zone; the cloud stores UTC-marked strings that mean the lock's local time.

### list_users

```yaml
action: ultraloq_cloud.list_users
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
response_variable: ultraloq_users
```

Each user includes `locks` (the locks they can open) and omits `password` and `cardid`.

### list_locks

```yaml
action: ultraloq_cloud.list_locks
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
response_variable: ultraloq_locks
```

### get_logs

History for one lock, or every lock when `lock_uuid` is omitted. This does not fire activity events. `start` and `end` are sent as `query.dateRange`, which is the date filter on the events feed. The logs endpoint's date field was only described as "a date range" in the Air bundle, so that key is the best match and was not captured live on `logs`.

```yaml
action: ultraloq_cloud.get_logs
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  lock_uuid: "0C:7F:ED:15:AA:71"
  page: 1
  limit: 30
  start: "2026-12-01T00:00:00Z"
  end: "2026-12-12T23:59:59Z"
response_variable: ultraloq_logs
```

Optional `user_id` and `access_type` (for example `128` for PIN) filter the query.

### add_user

PIN is 4 to 8 digits, the same rule as the Air UI. `lock_uuids` is optional; without it the person exists but cannot open a lock yet.

```yaml
action: ultraloq_cloud.add_user
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  name: Guest
  pin: "135790"
  tag: Guest
  lock_uuids:
    - "0C:7F:ED:15:AA:71"
  user_type: temporary
  start_date: "2026-12-12"
  end_date: "2026-12-20"
  start_time: "08:00"
  end_time: "18:00"
  weeks:
    - "1"
    - "2"
    - "3"
    - "4"
    - "5"
  times: 0
response_variable: ultraloq_add
```

Do not save real PINs in automations. Home Assistant keeps service-call traces. Prefer **Developer tools → Actions** for PIN changes. See [Security](#security).

### update_user

Sends the full user record, because partial updates were not verified. If you omit `pin`, the current PIN is sent back so it is not cleared, and it is not returned to you. Changing `pin` pushes the new code to every lock that person can open.

```yaml
action: ultraloq_cloud.update_user
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
  name: Guest
  pin: "246810"
response_variable: ultraloq_update
```

`pin_updated` is true only when a follow-up read shows the new PIN. The PIN itself is not in the response.

### set_user_enabled

`enabled: false` removes that person's access on **every** lock. Turning them back on does **not** restore it; grant each lock again. The response includes that warning.

```yaml
action: ultraloq_cloud.set_user_enabled
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
  enabled: false
```

### delete_user

Deletes the user and any remaining lock access.

```yaml
action: ultraloq_cloud.delete_user
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
```

### grant_lock_access

```yaml
action: ultraloq_cloud.grant_lock_access
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
  lock_uuids:
    - "0C:7F:ED:15:AA:71"
    - "0C:7F:ED:10:A8:C1"
  user_type: normal
```

One schedule is applied to every lock in the list. That is how the user-centric API works (`device_uuid` is an array, `user_id` is a single id).

### update_lock_access

Send only the fields you want to change. The current schedule is read and merged, then sent back in full. `enabled` pauses or resumes one user on those locks (`device/lock/access/user/status`) without rewriting the schedule unless you also send schedule fields.

```yaml
action: ultraloq_cloud.update_lock_access
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
  lock_uuids:
    - "0C:7F:ED:10:A8:C1"
  weeks:
    - "1"
    - "2"
    - "3"
    - "4"
    - "5"
  times: 4
```

### revoke_lock_access

```yaml
action: ultraloq_cloud.revoke_lock_access
data:
  config_entry_id: YOUR_CONFIG_ENTRY_ID
  user_id: 77220
  lock_uuids:
    - "0C:7F:ED:10:A8:C1"
```

## Activity

The integration polls `logs` and `events/scroll` on the scan interval. It de-duplicates rows by `id` and stores the id list plus the newest timestamp in `homeassistant.helpers.storage` (`ultraloq_cloud_activity_<entry id>`). That store is the cursor across restarts.

The first successful poll **seeds** the cursor and does not emit events, so installing this does not replay thousands of old rows. Later polls emit one `ultraloq_cloud_activity` event per new id. After the cursor exists, a poll keeps reading pages until it sees a known id, up to 5 pages of 30 rows on each feed. A longer outage can skip older rows; use `get_logs` for history.

`ultraloq_cloud_activity` data:

| Field | Meaning |
|---|---|
| `log_id` | Cloud row id |
| `lock_uuid`, `lock_name` | Lock |
| `user_id`, `user_name` | Person, when the cloud named one. `user_id` is `lockuser.id` from the log (the same id as User Center when it is filled in). |
| `action` | From the topic. `unlock` and `lock` are bolt motions. `disconnect` is `lock/disconnect`. `door_olt` is the captured `door/olt` alert; the bundle does not define `olt`. |
| `method` | From `access_type`. See the table below. |
| `timestamp` | `eventtime` |
| `topic` | Original topic, such as `lock/manual_unlock` |
| `access_type` | Raw code |
| `source` | `logs` or `events` |
| `entity_id` | The lock's last-activity sensor, when it exists |

| `access_type` | `method` |
|---|---|
| 6 | `auto` |
| 7 | `manual` |
| 128 | `pin` |
| 129 | `fingerprint` |
| 130 | `card` (key card / NFC credential) |
| 131 | `app` |
| 132 | `alexa` |
| 133 | `google` |
| 134 | `ifttt` |
| 135 | `smartthings` |
| 136 | `api` |
| 138, 139 | `homekit` (both codes are described as HomeKit) |
| anything else | `unknown` |

The action comes from the topic. The method comes from `access_type`. `lock/manual_unlock` with code 7 is action `unlock` and method `manual`. `lock/unlock` with code 128 is action `unlock` and method `pin`.

Notify when a specific person unlocks:

```yaml
alias: Roman Carr unlocked a door
triggers:
  - trigger: event
    event_type: ultraloq_cloud_activity
    event_data:
      user_name: Roman Carr
      action: unlock
actions:
  - action: notify.mobile_app_phone
    data:
      message: >-
        {{ trigger.event.data.user_name }} unlocked
        {{ trigger.event.data.lock_name }} via {{ trigger.event.data.method }}
```

The logbook module (`logbook.py`) describes the same event, so the row shows up on the lock's last-activity entity as "Roman Carr unlocked via pin".

### Websocket

A background socket to `wss://air.ultraloq.com/ws/` sends `{"cmd":"login","data":{"x-token":...}}` and a ping every 30 seconds. The capture showed no reply to either. Pushes that did arrive were `report.device.status` (battery and reported bolt state) and, in the client bundle, `report.device.online` and `report.event.new` (a count only, no log row). A status push updates sensors. An event-count push schedules a poll. If the socket never connects, polling still delivers activity. The socket is not required.

## Security

- Turn 2FA **off** on the ULTRALOQ account, and leave it off. Use a long password that is not reused on any other account. The password is sent to ULTRALOQ in the login JSON over TLS, which is how their API works, and Home Assistant stores it so it can log in again.
- The cloud returns every user's PIN and key-card number in plaintext (`user/page`, `device/lock/user/*`). This integration drops those fields before anything is stored in coordinator data, entity state, events, the logbook, or diagnostics. A log filter also scrubs `password`, `pin`, `token`, `cardid`, and JWTs if a debug log would have included them.
- `information/get/code` returns the account's admin lock code in plaintext. This integration never calls it.
- Lock and unlock command endpoints are not implemented.
- Do not put a real PIN in an automation or script. The trace will keep the service data. Use Developer tools for one-off PIN changes.
- Protect Home Assistant backups. They contain the config entry password and token.
- The ULTRALOQ token cannot be revoked from the client. It stays valid until `exp` (about 7 days) even if you remove the integration. Removing the integration deletes the copy Home Assistant stored; it does not invalidate the JWT at ULTRALOQ.

## What the API reference does not settle

These are implemented with the best reading of the Dec 12, 2026 notes and the 112 scrubbed calls, and called out where that reading is weak:

- The logs date filter key. Events use `query.dateRange`. The logs bundle only says "a date range". `get_logs` sends `query.dateRange` and does not claim that was captured on `logs`.
- `door/olt`. It is a real topic in the events feed. The notes do not define `olt`, so the action is `door_olt` rather than a guessed phrase such as "open too long".
- Bolt codes `-1` and `-2`. The shared formatter and the lock-detail page disagree. They are `transitional` on `list_locks` / diagnostics only.
- Whether the server enforces PIN length. The UI requires 4–8 digits, so this integration does too. A captured rejection for a bad length was not in the log.
- Whether `user/update` accepts a partial body. The UI sends the whole record, so this integration does too, including the current PIN and key card, and does not return either.
- The duplicate-PIN error body (`66003`) was not captured. The code is mapped to "That PIN is already used by another user."
- `code` 200 on a user or access write means the cloud accepted it. The Shed Door test in the notes was offline the whole time and still returned success. `cloud_confirmed` only checks the cloud's follow-up read.
- HomeKit is both `access_type` 138 and 139 in the notes. Both become method `homekit`.
- Access codes 131–136 and 138–139 are mapped from the bundle table. The scrubbed log sample showed 6, 7, 128, 129, and 130.
- The websocket login and ping received no acknowledgement in the capture. Realtime delivery is best-effort. Polling is the source of truth for activity.
- The same moment could theoretically appear in `logs` and `events/scroll` under two ids. De-duplication is by id only.
- `user/add` returns a `password` field that is an internal number, not the PIN. It is discarded.

## Development

```bash
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/ruff check .
.venv/bin/ruff format --check .
.venv/bin/pytest
```

Tests use `pytest-homeassistant-custom-component` (Home Assistant 2026.10) and fixtures derived from `api-calls-scrubbed.jsonl`. HTTP is mocked. Nothing calls `air.ultraloq.com`.

GitHub Actions runs Ruff, pytest, hassfest, and the HACS action.
