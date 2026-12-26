# Home Assistant Integration Plan

## Repository structure

```
ha-maveo/
├── hacs.json                              ← HACS metadata
├── custom_components/
│   └── maveo/
│       ├── manifest.json                  ← HA integration manifest
│       ├── const.py                       ← constants, platform list
│       ├── __init__.py                    ← setup / unload entry
│       ├── config_flow.py                 ← UI setup: email / password / region
│       ├── coordinator.py                 ← device state: pushed by the stick, and MQTT burst-poll (30 s)
│       ├── guest_coordinator.py           ← guest list via REST poll (60 s)
│       ├── cover.py                       ← garage door (open / close / stop)
│       ├── light.py                       ← garage light (on / off)
│       ├── binary_sensor.py               ← cloud connectivity
│       ├── sensor.py                      ← firmware, TTC, RSSI, buzzer + guest entities
│       ├── device_tracker.py              ← GPS location (HA map)
│       ├── camera.py                      ← guest QR codes (one per guest)
│       ├── services.py                    ← create_guest / remove_guest
│       ├── services.yaml                  ← service schema
│       ├── strings.json                   ← UI strings
│       ├── translations/en.json           ← English labels
│       ├── entity.py                      ← what every entity shares
│       ├── session.py                     ← account sign-in and token renewal
│       ├── quality_scale.yaml             ← Home Assistant's quality rules, one by one
│       └── api/                           ← everything that talks to Maveo, without Home Assistant
│           ├── auth.py                    ← sign-in and AWS credentials
│           ├── client.py                  ← REST calls, guest links
│           ├── config.py                  ← addresses and keys of each region
│           └── iot.py                     ← MQTT over WebSocket
├── maveo/                                 ← for the CLI: loads api/, adds Firebase and MaveoPro
├── cli.py
└── docs/
```

The code that talks to Maveo is in `custom_components/maveo/api/` so that HACS
installs are self-contained. It never imports Home Assistant: `cli.py` runs the same
files through the root `maveo/` package, and so needs the whole repository.

---

## Entities per physical device

| Platform        | Entity                  | State                              | Update source  |
|-----------------|-------------------------|------------------------------------|----------------|
| `cover`         | Garage door             | open / closed / opening / closing  | Device coord.  |
| `light`         | Garage light            | on / off                           | Device coord.  |
| `binary_sensor` | Cloud connectivity      | connected / disconnected           | Device coord.  |
| `sensor`        | Firmware version        | version string                     | Device coord.  |
| `sensor`        | Time-to-close           | minutes (0 = off)                  | Device coord.  |
| `sensor`        | WiFi RSSI               | dBm                                | Device coord.  |
| `sensor`        | Buzzer                  | on / off                           | Device coord.  |
| `device_tracker`| Garage location         | GPS on HA map                      | Device coord.  |

### Guest entities (one set per guest key, dynamic)

| Platform  | Entity               | State                          | Update source   |
|-----------|----------------------|--------------------------------|-----------------|
| `sensor`  | Guest `<name/id>`    | TTL remaining / expired        | Guest coord.    |
| `camera`  | Guest QR `<name/id>` | JPEG QR code of the share link | On demand       |

Guest entities are created automatically when a guest appears and are
removed from the entity registry when the guest is deleted (also at startup,
for a guest deleted while Home Assistant was stopped). A failed guest fetch
removes nothing.  The sensor shows TTL countdown with attributes:
rights, claimed status, app name (nametag1), OS, locale.  The camera entity
renders the encrypted deep link as a scannable QR code — point the Maveo app
at it on mobile to import the key.  It is disabled by default, because every
Home Assistant user can view a camera.

---

## Coordinators

### Device coordinator (`MaveoDeviceCoordinator`) — 30 s

1. Auto-refresh AWS temp credentials when they expire within 10 min
2. Reuse the open MQTT connection (or open it), read what the stick
   published on its own since the last poll, and send the status request.
   On a new connection the request is repeated every 5 s for up to 30 s:
   in #15 the stick answered only ~20 s after a connect. The REST `status`
   is not used: it can say `DISCONNECTED` while the stick answers over MQTT.
3. If the door status came, send the 9 read commands; each reply is matched
   to its request by key, with 3 s per request. The connection stays open.
4. Lay the new values over the last known ones: a read that got no reply
   keeps its last value. An indoor sensor that is no longer paired drops its
   readings.
5. `online` is true while a door status came. A poll without one keeps the
   last known state; the device shows offline only after 3 polls in a row
   without a door status (about 1.5 min). Diagnostics show `missed_polls`.

One MQTT connection per stick is kept open (`mqtt_link.py`) and shared by
polls and commands, under a lock so they never run at the same time. A
connection the broker closes is reopened at the next exchange, and a PINGREQ
is sent every 20 s between exchanges.

Between exchanges the connection is read continuously. The stick publishes
each change of door state (`StoA_s`) and of the light (`StoA_l_r`) on its
own, so the cover shows `opening`, then `open`, as they happen instead of at
the next poll (#14). A pushed door state also brings an offline device back
online. Each read holds the lock for at most 0.5 s, so a poll or a command
waits no longer than that.

Measured on a real stick (17 December 2026, integration disabled): the
stick answered each new connection within 1 s. Connections closed after
39.9 s (code 1011) because the WebSocket library's own pings got no answer from AWS IoT;
with those off and a PINGREQ every 20 s, a connection was still open after
3 min. With neither, the broker closes an idle connection at 90 s (1.5 × the
60 s MQTT keep-alive, code 1005). Diagnostics show `mqtt.connections_opened` and
`mqtt.last_connection_lifetime_s`.  After every command sent by the user, a 2 s wait
is inserted before the next coordinator refresh.

### Guest coordinator (`MaveoGuestCoordinator`) — 60 s

REST `list_user` per device.  Guest entities register a listener on this
coordinator via `async_add_listener`; new entities are added as new guests
appear.  Removed guests show as unavailable.

---

## Services

| Service              | Fields                                      | Effect                                           |
|----------------------|---------------------------------------------|--------------------------------------------------|
| `maveo.create_guest` | `device_id`, `ttl_hours`, `admin`           | Admin only. Creates guest, refreshes coordinator, returns `user_id`, `link` and `expires_at` |
| `maveo.remove_guest` | `device_id`, `user_id`                      | Admin only. Removes guest, refreshes coordinator |

---

## Config flow

```
Step 1 (user):
  email + password + region (EU / US)
  → authenticate() → if OK, create entry
  → unique ID = email (blocks duplicate accounts)
```

Credentials are stored in the HA config entry (encrypted at rest by HA).
Token refresh: AWS temp credentials are renewed transparently in the coordinator;
Cognito refresh token (~30 d) is used if available, falling back to
email+password re-auth.

---

## Implementation phases

| Phase | Scope                                               |
|-------|-----------------------------------------------------|
| 1     | Skeleton: `hacs.json`, manifest, const, `__init__`, config flow, library bundle |
| 2     | Device coordinator + cover, light, binary_sensor, sensor (device), device_tracker |
| 3     | Guest coordinator + guest sensor entities + camera (QR) |
| 4     | Services: create_guest, remove_guest                |
| 5     | Polish: strings, translations, service schema, README |
