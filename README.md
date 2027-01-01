# Maveo — Home Assistant Integration

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-41BDF5)](https://github.com/hacs/integration)
[![HA Version](https://img.shields.io/badge/Home%20Assistant-2026.3%2B-blue)](https://www.home-assistant.io/)
[![IoT Class](https://img.shields.io/badge/IoT%20class-Cloud%20Push-blue)](https://developers.home-assistant.io/docs/creating_integration_manifest#iot-class)
[![License: MIT](https://img.shields.io/github/license/yoda-jm/ha-maveo)](https://opensource.org/license/mit)
[![hassfest](https://github.com/yoda-jm/ha-maveo/actions/workflows/hassfest.yaml/badge.svg)](https://github.com/yoda-jm/ha-maveo/actions/workflows/hassfest.yaml)
[![HACS validation](https://github.com/yoda-jm/ha-maveo/actions/workflows/hacs.yaml/badge.svg)](https://github.com/yoda-jm/ha-maveo/actions/workflows/hacs.yaml)
[![Tests](https://github.com/yoda-jm/ha-maveo/actions/workflows/tests.yaml/badge.svg)](https://github.com/yoda-jm/ha-maveo/actions/workflows/tests.yaml)
[![Ruff](https://github.com/yoda-jm/ha-maveo/actions/workflows/lint.yaml/badge.svg)](https://github.com/yoda-jm/ha-maveo/actions/workflows/lint.yaml)
[![CodeQL](https://github.com/yoda-jm/ha-maveo/actions/workflows/codeql.yaml/badge.svg)](https://github.com/yoda-jm/ha-maveo/actions/workflows/codeql.yaml)

Control your **Marantec Maveo** garage door stick from Home Assistant.

> **Cloud integration** — requires an active internet connection and a Maveo account.
> All commands and state updates go through the Marantec cloud (AWS IoT + Cognito).
> The integration cannot operate offline or if the Marantec cloud is unreachable.
> The command line can also reach a stick through an MQTT broker at home:
> see [local mode](docs/local-mode.md).

---

## Supported devices

- Marantec **Maveo Connect** stick
- Marantec **Maveo BlueFi** stick, with or without its indoor temperature and humidity sensor

Every stick the account owns is added.

## What it is for

- See from anywhere whether the garage is open, and close it from the dashboard.
- Close the garage at night, or when everybody has left.
- Give a visitor a key that expires.
- Notice a door that gets slower, an early sign of wear.

## Features

| Entity | Description |
|--------|-------------|
| **Cover** — Garage door | Open, close, stop; live position (open / closed / opening / closing) |
| **Button** — Ventilate | Move the door to its ventilation position. Not created when the drive reports no learned intermediate OPEN position; refused at an intermediate position, where a press would close the door |
| **Light** — Garage light | Turn on/off, live state |
| **Binary sensor** — Connectivity | Cloud connection status |
| **Sensor** — Firmware | Stick firmware version |
| **Sensor** — Time-to-close | Auto-close timer in minutes |
| **Sensor** — WiFi signal | RSSI in dBm + SSID attribute. Disabled by default |
| **Sensor** — Buzzer | Buzzer state |
| **Sensor** — Opening time / Closing time | Seconds the last full travel took, whatever started it; its history shows a door that slows down |
| **Sensor** — Openings | How many times the door has opened since the sensor was added |
| **Sensor** — Last move started by | Home Assistant, the Maveo cloud (another client, such as the Maveo app), or neither (remote, wall button, auto-close timer). Unknown when the start was missed |
| **Device tracker** — Location | GPS coordinates shown on the HA map |
| **Sensor** — Guest key ×N | One per guest: TTL countdown, rights, claimed status, app name |
| **Camera** — Guest QR ×N | Scannable QR code per guest — point the Maveo app at it on mobile. Disabled by default |

Guest entities are created and removed automatically as guest keys are added or revoked.

---

## Installation via HACS

1. In HACS → **Integrations** → three-dot menu → **Custom repositories**
2. Add `https://github.com/yoda-jm/ha-maveo` — category **Integration**
3. Install **Maveo** and restart Home Assistant
4. **Settings → Integrations → Add** → search **Maveo**
5. Enter your Maveo email, password, and region (EU / US)

| Setting | Description |
|---------|-------------|
| Email | The email address of the Maveo account |
| Password | Its password. Accounts with two-step sign-in are not supported |
| Region | `EU` or `US`: where the account was created |

To change the password or the region later, choose **Reconfigure** from the integration's menu.

A stick added to the account shows up within 10 minutes, and one that leaves it is removed
within 20 minutes. If it left while Home Assistant was off, delete its device from its page.

Home Assistant stores the password and the sign-in token unencrypted in its configuration
folder, as it does for other cloud integrations. Keep backups of that folder private.

---

## No device found

The sign-in can succeed while the Maveo cloud lists no device for the account.
The integration then loads with no entity and raises a repair issue. It only
sees the sticks (Connect and BlueFi) that the account owns. Known and likely
causes:

- **Maveo Box**: issue #11 reports a box account for which the cloud answers
  `list_device` with an empty HTTP 204. The box is an older, nymea-based hub
  with a local API; it is not supported here. This is one report, not a
  confirmed rule.
- **Guest access**: the stick belongs to another account, which shared it.
  `list_device` lists owned devices only. Sign in with the owner's account.
  (Assumed from the API, not tested.)
- **Other region**: the stick is registered in the US cloud and the entry uses
  EU, or the reverse.

To help find out, run `python cli.py devices` and `python cli.py pro-customer`
(see [Development / CLI](#development--cli)) and report in an issue what
`devices` prints and the `type=` of each device `pro-customer` lists. Leave out
the rest of the `pro-customer` output: it holds your name, address and serial
numbers.

## Services

### `maveo.create_guest`

Creates a time-limited guest key for a device. Only administrators can call it
(automations can too). It returns `user_id`, `link` (the share link) and `expires_at`.

Each key also has a QR camera, disabled by default: the QR code opens the garage, and
every Home Assistant user can view an enabled camera. To show it, enable the entity from
the device page. Cameras created before this change stay enabled.

| Field | Required | Default | Description |
|-------|----------|---------|-------------|
| `device_id` | ✓ | — | The stick: pick its device in the editor. The numeric Maveo device ID still works |
| `ttl_hours` | — | 24 | Validity in hours (1–720) |
| `admin` | — | false | Full remote access without geofence restriction |

Create a 4-hour key and send its link to a phone:

```yaml
script:
  garage_guest_key:
    sequence:
      - action: maveo.create_guest
        data:
          device_id: YOUR_DEVICE_ID  # pick the device in the visual editor
          ttl_hours: 4
        response_variable: guest
      - action: notify.mobile_app_my_phone
        data:
          message: "Garage key: {{ guest.link }} (valid until {{ guest.expires_at }})"
```

### `maveo.remove_guest`

Revokes a guest key immediately. Only administrators can call it.

| Field | Required | Description |
|-------|----------|-------------|
| `device_id` | ✓ | The stick, as above |
| `user_id` | ✓ | Guest UUID (shown in the guest sensor's attributes) |

### Example: close the garage at night

```yaml
automation:
  - alias: Close the garage at night
    triggers:
      - trigger: time
        at: "22:00:00"
    conditions:
      - condition: state
        entity_id: cover.garage_garage_door
        state: open
    actions:
      - action: cover.close_cover
        target:
          entity_id: cover.garage_garage_door
```

The door then moves with nobody watching it: make sure its safety devices work.

---

## Update frequency

| Data | Interval |
|------|----------|
| Door and light | As soon as the stick reports a change, usually within 1 or 2 s — MQTT |
| All device values (door, light, WiFi…) | 30 s — MQTT burst-poll, also in case a message gets lost |
| Guest key list | 60 s — REST |
| Sticks on the account | 10 min — REST |
| Door position while the door moves | 2 s |
| After any user command | Immediate refresh (2 s delay) |

---

## Known limitations

- A change made while the connection to the cloud is down, or whose message gets lost, shows
  up at the next check, up to 30 seconds later.
- Only full opening and closing travels are timed, from the message that says the door
  moves. When that message is missed, only a travel started from Home Assistant is timed.
- The stick does not say who sent a command, so guest keys and phones cannot be told apart:
  they all show as the Maveo cloud. A phone that reaches the stick without the cloud would
  show as a remote.
- Only the sticks the account owns are listed, not the doors someone shared with it.
- The Maveo Box is not supported.

## Troubleshooting

- **Home Assistant asks to sign in again**: Maveo rejected the stored password. Enter the
  current one.
- **Entities are unavailable**: the stick did not answer three checks in a row, 30 seconds
  apart. Check its WiFi and whether the Maveo app reaches it, then restart the stick. The
  log says so once, and once more when the stick answers again.
- **No entity at all**: see [No device found](#no-device-found).
- **Anything else**: turn on debug logging, reproduce the problem, then attach the log and
  the [diagnostics](#reporting-a-bug) to an issue. Unlike the diagnostics, the log is not
  redacted: read it before you share it.

```yaml
logger:
  logs:
    custom_components.maveo: debug
```

## Coming from markwallsgrove/ha-maveo

Your account, entities, entity IDs, names and history are kept. In HACS:

1. Open the old **Maveo** and choose **Remove**. HACS asks you to delete the integration's configuration first: choose **Ignore**, and keep the integration in Home Assistant.
2. Add `https://github.com/yoda-jm/ha-maveo` as a custom repository and download **Maveo**.
3. Restart Home Assistant.

A **Ventilate** button appears if your door supports it, and guest keys show the name of the phone that uses them.

## Upgrading from 0.1.0

Automations and templates that use these need a change:

- **Stick type** reads `bluefi` or `connect` instead of `BlueFi` or `Connect`, and
  **Indoor sensor** reads `not_paired` instead of `not paired`. The interface shows them as
  before.
- `maveo.create_guest` no longer posts a notification with the link: it returns the link to
  the script that called it. See [the example](#maveocreate_guest).

Guest entities are now called **Guest Pixel** instead of **Guest: Pixel**. Their entity IDs do
not change.

The WiFi signal, the stick type and the guest QR cameras are disabled on new installations.
Those you already have stay enabled.

## Removal

1. **Settings → Devices & services → Maveo** → three-dot menu → **Delete**.
2. Remove **Maveo** from HACS and restart Home Assistant.

Nothing changes on the Maveo account: guest keys stay valid until they expire or you
revoke them.

---

## Protocol

- **Authentication**: AWS Cognito USER_PASSWORD_AUTH → Identity Pool → temp AWS credentials
- **Device control**: MQTT 3.1.1 over WebSocket (SigV4 header auth) to AWS IoT Core
- **Management**: Marantec REST API (`/admin`, `/user` endpoints)

Full protocol documentation is in [`docs/`](docs/), including reverse-engineering notes.

---

## Development / CLI

```bash
git clone https://github.com/yoda-jm/ha-maveo && cd ha-maveo
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
python cli.py configure          # save credentials to OS keychain
python cli.py devices            # list devices
python cli.py info <device_id>   # query all IoT sensors
python cli.py share-guest <device_id> <user_id>  # generate guest QR link
python cli.py bugreport          # collect info for all devices (paste into GitHub issue)
python cli.py bugreport <device_id>          # same, single device
python cli.py bugreport --verbose            # include raw IoT JSON responses
python cli.py bugreport --no-redact          # include serial, MAC, IP, GPS, session in plain text
```

With a stick redirected to an MQTT broker at home, `--local` needs no Maveo account. See
[local mode](docs/local-mode.md) for the setup and its limits:

```bash
python cli.py --local <broker> devices           # listen for sticks and show their ids
python cli.py --local <broker> info <device_id>
```

### Reporting a bug

In Home Assistant, open **Settings > Devices & services > Maveo**, choose
**Download diagnostics** from the menu and attach the file to your GitHub
issue. It shows why each stick was last unreachable. Your email, password,
guest keys, serial numbers, location and Wi-Fi details are redacted.

Without Home Assistant, run the following command and paste the output into
your GitHub issue:

```bash
python cli.py bugreport
```

Sensitive fields (serial number, MAC address, IP address, GPS coordinates, session UUID) are
redacted by default. Add `--no-redact` only if you are comfortable sharing them.

### Tests

The tests run Home Assistant with the integration against local fakes, so no
Maveo account, stick or door is needed and nothing moves a real door:

- Cognito (login and AWS credentials) is a [moto](https://github.com/getmoto/moto) server;
- the REST admin API is a local aiohttp server;
- the stick is a local MQTT-over-WebSocket server that answers like a Connect
  or BlueFi stick and records the commands it receives.

```bash
python3.14 -m venv .venv && source .venv/bin/activate
pip install -r requirements_test.txt
ruff check .
mypy custom_components tests
pytest --cov
```

The tests must cover every line and branch of the integration.

The fakes are adapted from the ones Mark Wallsgrove
([@markwallsgrove](https://github.com/markwallsgrove)) wrote in
[#17](https://github.com/yoda-jm/ha-maveo/pull/17).

---

## Credits

The local mode builds on what **baptiste_hl**, **kouli** and **blind-coder** found and shared
on the [Home Assistant forum](https://community.home-assistant.io/t/278761): see
[who found what](docs/local-mode.md#who-found-this).

Keeping guest keys to administrators, and keeping them out of notifications and logs, comes
from [Mark Wallsgrove](https://github.com/markwallsgrove)'s
[fork](https://github.com/markwallsgrove/ha-maveo/pull/1). So do Reconfigure and the detection
of added and removed sticks ([PR 2](https://github.com/markwallsgrove/ha-maveo/pull/2)), and
the opening and closing times ([PR 3](https://github.com/markwallsgrove/ha-maveo/pull/3)). The
device picker of the guest services, the quieter log and parts of this README follow the fork too.

---

## Disclaimer

This integration is reverse-engineered from the Maveo Android app and is not affiliated
with or endorsed by Marantec. Use at your own risk.
