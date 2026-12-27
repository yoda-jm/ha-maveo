#!/usr/bin/env python3
"""
Maveo CLI — quick tool to play with the Maveo cloud API.

Credentials are resolved in this order:
  1. Environment variables  MAVEO_EMAIL / MAVEO_PASSWORD
  2. OS keychain            (after running: python cli.py configure)
  3. Interactive prompt     (fallback)

Usage:
    python cli.py configure                    # save credentials to OS keychain
    python cli.py login                        # test login
    python cli.py devices                      # list devices
    python cli.py status <device_id>           # cloud connectivity (CONNECTED/offline)
    python cli.py guests <device_id>           # list guest users
    python cli.py add-guest <device_id> <ttl> [--admin]  # create guest (default: restricted)
    python cli.py edit-guest <device_id> <user_id> [--admin|--restricted] [--name NAME]
    python cli.py remove-guest <device_id> <user_id>
    python cli.py share-guest <device_id> <user_id> [--name NAME] [--location LOC] [--latitude LAT] [--longitude LON]
    python cli.py decode-link <url>            # decrypt a guest deep link
    python cli.py rename <device_id> <new_name>
    python cli.py info <device_id>             # query all IoT sensors and display
    python cli.py bugreport <device_id>        # collect all info for a GitHub bug report (redacted by default)
    python cli.py firebase-token               # get Firebase Installation auth token
    python cli.py firebase-rc                  # fetch Firebase Remote Config
    python cli.py pro-customer                 # MaveoPro profile + devices (api.yourgateway.io)
    python cli.py --region US devices

With a stick redirected to an MQTT broker at home, and no Maveo account
(see docs/local-mode.md):
    python cli.py --local <broker> devices     # listen for sticks and show their ids
    python cli.py --local <broker> info <device_id>
    python cli.py --local <broker> control <device_id> light-on
    python cli.py --local <broker> raw <device_id> <json>
    python cli.py --local <broker> bugreport <device_id>
"""

import argparse
import asyncio
import getpass
import os
import sys
from datetime import UTC

import aiohttp

from maveo import (
    DOOR_POSITION_NAMES,
    RIGHTS_ADMIN,
    RIGHTS_RESTRICTED,
    APIError,
    AuthError,
    Command,
    Device,
    FirebaseError,
    MaveoClient,
    MaveoIoTClient,
    MaveoProClient,
    MaveoProError,
    Region,
    authenticate,
    decode_guest_link,
    fetch_remote_config,
    get_config,
    get_installation_token,
)
from maveo.local import LocalClient, LocalError, discover, parse_broker

KEYRING_SERVICE = "maveo"
KEYRING_EMAIL_KEY = "_account"


# ---------------------------------------------------------------------------
# Credential resolution
# ---------------------------------------------------------------------------

def _keyring():
    try:
        import keyring
        return keyring
    except ImportError:
        return None


def get_credentials() -> tuple[str, str]:
    email = os.environ.get("MAVEO_EMAIL")
    password = os.environ.get("MAVEO_PASSWORD")

    if email and password:
        return email, password

    kr = _keyring()
    if kr:
        stored_email = kr.get_password(KEYRING_SERVICE, KEYRING_EMAIL_KEY)
        if stored_email:
            stored_password = kr.get_password(KEYRING_SERVICE, stored_email)
            if stored_password:
                email = email or stored_email
                password = password or stored_password
                if email and password:
                    return email, password

    if not email:
        email = input("Email: ").strip()
    if not password:
        password = getpass.getpass("Password: ")

    return email, password


def save_credentials(email: str, password: str) -> None:
    kr = _keyring()
    if kr is None:
        print("keyring is not installed — run:  pip install keyring", file=sys.stderr)
        sys.exit(1)
    kr.set_password(KEYRING_SERVICE, KEYRING_EMAIL_KEY, email)
    kr.set_password(KEYRING_SERVICE, email, password)


def delete_credentials() -> None:
    kr = _keyring()
    if kr is None:
        return
    email = kr.get_password(KEYRING_SERVICE, KEYRING_EMAIL_KEY)
    if email:
        kr.delete_password(KEYRING_SERVICE, email)
        kr.delete_password(KEYRING_SERVICE, KEYRING_EMAIL_KEY)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------

def cmd_configure():
    print("Enter your Maveo credentials (stored in the OS keychain).")
    email = input("Email: ").strip()
    password = getpass.getpass("Password: ")
    save_credentials(email, password)
    print(f"Credentials for {email} saved.")


def cmd_logout():
    delete_credentials()
    print("Credentials removed from keychain.")


async def _login(session, config):
    email, password = get_credentials()
    print(f"Authenticating as {email}...")
    auth = await authenticate(session, email, password, config)
    return auth


async def cmd_login(session, config):
    auth = await _login(session, config)
    print(f"  identity_id : {auth.identity_id}")
    print(f"  expires     : {auth.expiration}")


async def cmd_devices(session, config):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    devices = await client.list_devices()
    if not devices:
        print("No devices found.")
        return
    print(f"Found {len(devices)} device(s):")
    for d in devices:
        print(f"  [{d.id}]  {d.name}  (type={d.device_type})")


async def cmd_status(session, config, device_id: str):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    s = await client.get_device_status(device_id)
    print(f"Device  : {s.device}")
    print(f"Mobile  : {s.mobile}")
    print(f"Session : {s.session}")


async def cmd_guests(session, config, device_id: str):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    users = await client.list_guest_users(device_id)
    if not users:
        print("No guest users.")
        return
    print(f"Found {len(users)} guest user(s):")
    for u in users:
        level = "admin" if u.rights == "1" else "restricted"
        tags = " / ".join(t for t in [u.nametag1, u.nametag2, u.nametag3] if t)
        claimed = "claimed" if u.is_claimed else "unclaimed"
        print(f"  [{u.user_id}]  {level}  {claimed}  ttl={u.ttl}"
              + (f"  ({tags})" if tags else ""))


async def cmd_add_guest(session, config, device_id: str, ttl: int, admin: bool):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    rights = RIGHTS_ADMIN if admin else RIGHTS_RESTRICTED
    u = await client.add_guest_user(device_id, ttl, rights=rights)
    print("Guest user created:")
    print(f"  user_id : {u.user_id}")
    print(f"  token   : {u.token}")
    print(f"  rights  : {'admin' if u.rights == '1' else 'restricted'}")
    print(f"  ttl     : {u.ttl}")


async def cmd_edit_guest(session, config, device_id: str, user_id: str,
                   rights: int | None, name: str | None):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    await client.edit_guest_user(device_id, user_id,
                           rights=rights,
                           nametag1=name)
    print(f"Guest user {user_id} updated.")


async def cmd_remove_guest(session, config, device_id: str, user_id: str):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    await client.remove_guest_user(device_id, user_id)
    print(f"Guest user {user_id} removed.")


async def _ask(iot, command: dict, key: str, timeout: float = 3.0) -> dict | None:
    """Send a read command and return the message that holds its answer.

    Other messages can come first: the state dump of a BlueFi stick, a change
    of the door, or the answer to another client.
    """
    await iot.send(command)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while (left := deadline - loop.time()) > 0:
        pkt = await iot.receive(timeout=left)
        if pkt is None:
            return None
        data = pkt.get("json")
        if isinstance(data, dict) and key in data:
            return data
    return None


async def _send_and_listen(iot, command: dict, topic: str, listen: float):
    """Send a command and print all the messages that follow."""
    print(f"Subscribed: {await iot.subscribe()}")
    await iot.send(command, topic=topic)
    print(f"Sent. Listening for {listen}s...")
    deadline = asyncio.get_running_loop().time() + listen
    while asyncio.get_running_loop().time() < deadline:
        pkt = await iot.receive(timeout=1.0)
        if pkt:
            print(f"  << {pkt}")


async def _fetch_device_info(session, auth, config, device_id: str, need_gps: bool, need_name: bool) -> dict:
    """Fetch device name and/or GPS from the stick via MQTT."""
    result = {}

    async def _run():
        async with MaveoIoTClient(session, auth, config, device_id) as iot:
            await iot.subscribe()
            if need_name:
                await iot.send(Command.NAME_READ)
                pkt = await iot.receive(timeout=3.0)
                if pkt and "json" in pkt:
                    result["name"] = pkt["json"].get("StoA_name_r", "")
            if need_gps:
                await iot.send(Command.GPS_READ)
                pkt = await iot.receive(timeout=3.0)
                if pkt and "json" in pkt:
                    d = pkt["json"]
                    if d.get("StoA_gps") == 0:
                        result["lat"] = d.get("lat", 0.0)
                        result["lng"] = d.get("lng", 0.0)

    await _run()
    return result


async def cmd_share_guest(session, config, device_id: str, user_id: str,
                    device_name: str | None, location_name: str | None,
                    latitude: float | None, longitude: float | None):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    users = await client.list_guest_users(device_id)
    guest = next((u for u in users if u.user_id == user_id), None)
    if guest is None:
        print(f"Guest user {user_id} not found.", file=sys.stderr)
        sys.exit(1)

    need_name = device_name is None
    need_gps  = latitude is None or longitude is None

    if need_name or need_gps:
        print("Fetching device data from stick via MQTT...")
        info = await _fetch_device_info(session, auth, config, device_id, need_gps=need_gps, need_name=need_name)
        if need_name:
            device_name = info.get("name") or device_id
        if need_gps:
            latitude  = info.get("lat", 0.0)
            longitude = info.get("lng", 0.0)

    if location_name is None:
        location_name = device_name

    link = client.generate_guest_link(
        guest, device_id, device_name,
        location_name=location_name,
        latitude=latitude,
        longitude=longitude,
    )
    print(link)


def cmd_decode_link(url: str):
    try:
        payload = decode_guest_link(url)
    except ValueError as e:
        print(f"Failed to decode link: {e}", file=sys.stderr)
        sys.exit(1)
    for k, v in payload.items():
        print(f"  {k:15s} : {v}")


_ACTIONS = {
    "light-on":     Command.LIGHT_ON,
    "light-off":    Command.LIGHT_OFF,
    "garage-open":  Command.GARAGE_OPEN,
    "garage-close": Command.GARAGE_CLOSE,
    "garage-stop":  Command.GARAGE_STOP,
    "status":       Command.STATUS,
}

async def cmd_control(session, config, device_id: str, action: str, listen: float):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)

    # The cloud status field is an unreliable liveness signal — it can report a
    # stale disconnect while the device still answers over MQTT — so we probe
    # rather than gate on it. (The session UUID is not needed for MQTT topics.)
    status = await client.get_device_status(device_id)
    if not status.is_online:
        print(f"Warning: cloud reports status '{status.device}'; sending anyway...", file=sys.stderr)
    print(f"Device  : {status.device}")
    print(f"Sending : {action} → {_ACTIONS[action]}")

    async with MaveoIoTClient(session, auth, config, device_id) as iot:
        await _send_and_listen(iot, _ACTIONS[action], f"{device_id}/cmd", listen)


def _parse_payload(payload: str) -> dict:
    import json as _json

    try:
        return _json.loads(payload)
    except _json.JSONDecodeError as e:
        print(f"Invalid JSON: {e}", file=sys.stderr)
        sys.exit(1)


async def cmd_raw(session, config, device_id: str, payload: str, listen: float, topic: str | None):
    """Send a raw JSON payload to the device command topic and print all responses."""
    import json as _json

    command = _parse_payload(payload)
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)

    status = await client.get_device_status(device_id)
    if not status.is_online:
        print(f"Warning: cloud reports status '{status.device}'; sending anyway...", file=sys.stderr)

    cmd_topic = topic or f"{device_id}/cmd"
    print(f"Device  : {status.device}")
    print(f"Topic   : {cmd_topic}")
    print(f"Payload : {_json.dumps(command)}")

    async with MaveoIoTClient(session, auth, config, device_id) as iot:
        await _send_and_listen(iot, command, cmd_topic, listen)


async def cmd_info(session, config, device_id: str):
    """Query all IoT read commands and display results in a human-readable form."""
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)

    status = await client.get_device_status(device_id)
    if not status.is_online:
        print(f"Warning: cloud reports status '{status.device}'; probing device anyway...", file=sys.stderr)

    async with MaveoIoTClient(session, auth, config, device_id) as iot:
        results = await _read_all(iot)

    print(f"{'Device ID':<20}: {device_id}")
    print(f"{'Cloud status':<20}: {status.device}")
    print()
    _print_info(results)


def _print_info(results: dict):
    for label, data in results.items():
        if data is None:
            print(f"  {label:<18}: (no response)")
            continue

        if label == "Door status":
            val = data.get("StoA_s")
            name = DOOR_POSITION_NAMES.get(val, f"unknown({val})")
            print(f"  {label:<18}: {name} (raw={val})")
        elif label == "Firmware":
            print(f"  {label:<18}: {data.get('StoA_v', '?')}")
        elif label == "Light":
            val = data.get("StoA_l_r")
            print(f"  {label:<18}: {'on' if val else 'off'}")
        elif label == "Serial":
            print(f"  {label:<18}: {data.get('StoA_serial', '?')}")
        elif label == "Device name":
            print(f"  {label:<18}: {data.get('StoA_name_r', '?')}")
        elif label == "Time-to-close":
            val = data.get("StoA_ttc_r", 0)
            print(f"  {label:<18}: {'disabled' if val == 0 else f'{val} min'}")
        elif label == "Buzzer":
            val = data.get("StoA_buzzer_r")  # "0" or "1", as text
            print(f"  {label:<18}: {'on' if str(val) == '1' else 'off'}")
        elif label == "GPS":
            if data.get("StoA_gps") == 0:
                print(f"  {label:<18}: lat={data.get('lat')}, lng={data.get('lng')}")
            else:
                print(f"  {label:<18}: unavailable")
        elif label == "WiFi":
            ssid = data.get("ssid", "?")
            ip   = data.get("ip", "?")
            mac  = data.get("mac", "?")
            rssi = data.get("rssi", "?")
            print(f"  {label:<18}: ssid={ssid}  ip={ip}  mac={mac}  rssi={rssi} dBm")


_READ_COMMANDS = [
    ("Door status",   Command.STATUS,      "StoA_s"),
    ("Firmware",      Command.VERSION,     "StoA_v"),
    ("Light",         Command.LIGHT_READ,  "StoA_l_r"),
    ("Serial",        Command.SERIAL,      "StoA_serial"),
    ("Device name",   Command.NAME_READ,   "StoA_name_r"),
    ("Time-to-close", Command.TTC_READ,    "StoA_ttc_r"),
    ("Buzzer",        Command.BUZZER_READ, "StoA_buzzer_r"),
    ("GPS",           Command.GPS_READ,    "StoA_gps"),
    ("WiFi",          Command.WIFI_READ,   "StoA_wifi_ap"),
]


async def _read_all(iot) -> dict[str, dict | None]:
    """Answer of the stick to each read command, None if it did not answer."""
    await iot.subscribe()
    return {label: await _ask(iot, cmd, key) for label, cmd, key in _READ_COMMANDS}


async def _bugreport_device(session, client, auth, config, device: "Device", redact: bool, verbose: bool) -> list[str]:
    """Return report lines for a single device."""
    lines = [f"=== Device: {device.name} ({device.id}) ===", ""]

    lines.append("--- Cloud Status ---")
    try:
        status = await client.get_device_status(device.id)
        session_display = "(empty)" if not status.session else (
            "<redacted>" if redact else status.session
        )
        online_label = "online" if status.is_online else "offline"
        lines += [
            f"Device    : {status.device} ({online_label})",
            f"Mobile    : {status.mobile}",
            f"Session   : {session_display}",
        ]
        online = status.is_online
    except Exception as e:  # noqa: BLE001 - report the error and keep going
        lines.append(f"ERROR fetching status: {e}")
        online = False

    lines += ["", "--- IoT Sensors ---"]

    if not online:
        lines.append("(cloud reported device offline — probing over MQTT anyway)")

    try:
        async with MaveoIoTClient(session, auth, config, device.id) as iot:
            results = await _read_all(iot)
    except Exception as e:  # noqa: BLE001 - report the error and keep going
        lines.append(f"ERROR fetching IoT data: {e}")
        return lines

    return lines + _sensor_lines(results, redact, verbose)


def _sensor_lines(results: dict, redact: bool, verbose: bool) -> list[str]:
    import json as _json

    lines = []
    for label, _, _ in _READ_COMMANDS:
        data = results.get(label)
        if data is None:
            lines.append(f"  {label:<18}: (no response)")
            continue

        if label == "Door status":
            val = data.get("StoA_s")
            name = DOOR_POSITION_NAMES.get(val, f"unknown({val})")
            lines.append(f"  {label:<18}: {name} (raw={val})")
        elif label == "Firmware":
            lines.append(f"  {label:<18}: {data.get('StoA_v', '?')}")
        elif label == "Light":
            val = data.get("StoA_l_r")
            lines.append(f"  {label:<18}: {'on' if val else 'off'}")
        elif label == "Serial":
            val = data.get("StoA_serial", "?")
            lines.append(f"  {label:<18}: {'<redacted>' if redact else val}")
        elif label == "Device name":
            lines.append(f"  {label:<18}: {data.get('StoA_name_r', '?')}")
        elif label == "Time-to-close":
            val = data.get("StoA_ttc_r", 0)
            lines.append(f"  {label:<18}: {'disabled' if val == 0 else f'{val} min'}")
        elif label == "Buzzer":
            val = data.get("StoA_buzzer_r")  # "0" or "1", as text
            lines.append(f"  {label:<18}: {'on' if str(val) == '1' else 'off'}")
        elif label == "GPS":
            if data.get("StoA_gps") == 0:
                lat, lng = data.get("lat"), data.get("lng")
                lines.append(f"  {label:<18}: {'<redacted>' if redact else f'lat={lat}, lng={lng}'}")
            else:
                lines.append(f"  {label:<18}: unavailable")
        elif label == "WiFi":
            ssid = data.get("ssid", "?")
            ip   = data.get("ip", "?")
            mac  = data.get("mac", "?")
            rssi = data.get("rssi", "?")
            if redact:
                mac = "<redacted>"
                ip  = "<redacted>"
            lines.append(f"  {label:<18}: ssid={ssid}  ip={ip}  mac={mac}  rssi={rssi} dBm")

        if verbose and data is not None:
            lines.append(f"    raw: {_json.dumps(data)}")

    return lines


def _version() -> str:
    import importlib.metadata

    try:
        version = importlib.metadata.version("maveo")
    except importlib.metadata.PackageNotFoundError:
        try:
            import json as _json
            import os as _os
            _manifest = _os.path.join(
                _os.path.dirname(__file__),
                "custom_components", "maveo", "manifest.json",
            )
            with open(_manifest) as _f:
                version = _json.load(_f).get("version", "unknown")
        except Exception:  # noqa: BLE001 - report the error and keep going
            version = "unknown"
    return version


async def cmd_bugreport(session, config, device_id: str | None, redact: bool, verbose: bool):
    """Collect all available device info into a single pasteable bug report."""
    from datetime import datetime

    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)

    version = _version()
    now = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    if device_id:
        devices = [Device(id=device_id, name=device_id, device_type="unknown")]
    else:
        try:
            devices = await client.list_devices()
        except Exception as e:  # noqa: BLE001 - report the error and keep going
            print(f"ERROR listing devices: {e}", file=sys.stderr)
            sys.exit(1)

    lines = [
        "```",
        "Maveo Bug Report",
        f"Generated : {now}",
        f"Region    : {config.region if hasattr(config, 'region') else 'unknown'}",
        f"Version   : {version}",
        f"Devices   : {len(devices)}",
    ]

    for device in devices:
        lines.append("")
        lines.extend(await _bugreport_device(session, client, auth, config, device, redact, verbose))

    lines.append("```")
    print("\n".join(lines))


def cmd_firebase_token():
    """Obtain a Firebase Installation auth token for the Maveo app project."""
    try:
        tok = get_installation_token()
    except FirebaseError as e:
        print(f"Firebase error: {e}", file=sys.stderr)
        sys.exit(1)
    print(f"fid         : {tok.fid}")
    print(f"auth_token  : {tok.auth_token}")
    print(f"expires_in  : {tok.expires_in}")
    print(f"refresh_tok : {tok.refresh_token}")


def cmd_firebase_rc():
    """Fetch Firebase Remote Config using a freshly obtained installation token."""
    try:
        tok = get_installation_token()
        rc = fetch_remote_config(tok)
    except FirebaseError as e:
        print(f"Firebase error: {e}", file=sys.stderr)
        sys.exit(1)
    import json
    print(json.dumps(rc, indent=2))


async def cmd_pro_customer(session, config, email: str):
    auth = await _login(session, config)
    pro = MaveoProClient(auth, email)
    c = pro.get_customer()
    print(f"Name    : {c.full_name}")
    print(f"Email   : {c.email}")
    if c.phone:
        print(f"Phone   : {c.phone}")
    if c.address_formatted:
        print(f"Address : {c.address_formatted}")
    if c.created:
        print(f"Created : {c.created}")
    if c.updated:
        print(f"Updated : {c.updated}")
    if not c.devices:
        print("Devices : (none)")
    else:
        print(f"Devices : {len(c.devices)}")
        for d in c.devices:
            print(f"  [{d.serial_number}]  type={d.device_type}")


async def cmd_rename(session, config, device_id: str, name: str):
    auth = await _login(session, config)
    client = MaveoClient(session, auth, config)
    await client.set_device_name(device_id, name)
    print(f"Device {device_id} renamed to '{name}'.")


# ---------------------------------------------------------------------------
# Local broker
# ---------------------------------------------------------------------------

LOCAL_COMMANDS = ("devices", "info", "control", "raw", "bugreport")


async def cmd_local_devices(client: LocalClient, listen: float):
    print(f"Listening for {listen:g}s (Ctrl-C to stop). A stick shows up when it says something:")
    print("turn the garage light on or off, move the door, or unplug the stick and plug it back in.")
    found = set()
    async for device_id, name in discover(client, listen):
        found.add(device_id)
        print(f"  [{device_id}]  {name or '(asking its name...)'}", flush=True)
    if not found:
        print("No stick heard. See docs/local-mode.md, \"No stick heard\".")


async def _run_local_command(args):
    """Run a command through a broker at home, without the Maveo cloud."""
    if args.command not in LOCAL_COMMANDS:
        raise LocalError(
            f"'{args.command}' needs the Maveo cloud. With --local: {', '.join(LOCAL_COMMANDS)}"
        )
    device_id = getattr(args, "device_id", None)
    if args.command == "bugreport" and not device_id:
        raise LocalError("With --local, bugreport needs a device id: 'devices' shows it")
    command = _parse_payload(args.payload) if args.command == "raw" else None
    host, port = parse_broker(args.local)
    password = None
    if args.local_user:
        password = os.environ.get("MAVEO_LOCAL_PASSWORD") or getpass.getpass("Broker password: ")

    async with LocalClient(host, port, args.local_user, password, device_id or "") as iot:
        if args.command == "devices":
            await cmd_local_devices(iot, args.listen)
        elif args.command == "control":
            print(f"Sending : {args.action} → {_ACTIONS[args.action]}")
            await _send_and_listen(iot, _ACTIONS[args.action], f"{device_id}/cmd", args.listen)
        elif args.command == "raw":
            await _send_and_listen(iot, command, args.topic or f"{device_id}/cmd", args.listen)
        elif args.command == "info":
            results = await _read_all(iot)
            print(f"{'Device ID':<20}: {device_id}")
            print(f"{'Local broker':<20}: {host}:{port}")
            print()
            _print_info(results)
        elif args.command == "bugreport":
            from datetime import datetime

            results = await _read_all(iot)
            print("\n".join([
                "```",
                "Maveo Bug Report",
                f"Generated : {datetime.now(UTC).strftime('%Y-%m-%dT%H:%M:%SZ')}",
                "Mode      : local broker",
                f"Version   : {_version()}",
                "",
                f"=== Device: {device_id} ===",
                "",
                *_sensor_lines(results, not args.no_redact, args.verbose),
                "```",
            ]))


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

async def _run_cloud_command(args):
    """Run a command that signs in to the Maveo cloud."""
    config = get_config(Region(args.region))
    async with aiohttp.ClientSession() as session:
        if args.command == "login":
            await cmd_login(session, config)
        elif args.command == "devices":
            await cmd_devices(session, config)
        elif args.command == "status":
            await cmd_status(session, config, args.device_id)
        elif args.command == "guests":
            await cmd_guests(session, config, args.device_id)
        elif args.command == "add-guest":
            await cmd_add_guest(session, config, args.device_id, args.ttl, args.admin)
        elif args.command == "edit-guest":
            rights = RIGHTS_ADMIN if args.admin else (RIGHTS_RESTRICTED if args.restricted else None)
            await cmd_edit_guest(session, config, args.device_id, args.user_id, rights, args.name)
        elif args.command == "remove-guest":
            await cmd_remove_guest(session, config, args.device_id, args.user_id)
        elif args.command == "share-guest":
            await cmd_share_guest(session, config, args.device_id, args.user_id, args.name,
                            args.location, args.latitude, args.longitude)
        elif args.command == "info":
            await cmd_info(session, config, args.device_id)
        elif args.command == "bugreport":
            await cmd_bugreport(session, config, args.device_id, redact=not args.no_redact, verbose=args.verbose)
        elif args.command == "control":
            await cmd_control(session, config, args.device_id, args.action, args.listen)
        elif args.command == "raw":
            await cmd_raw(session, config, args.device_id, args.payload, args.listen, args.topic)
        elif args.command == "pro-customer":
            email = args.email or get_credentials()[0]
            await cmd_pro_customer(session, config, email)
        elif args.command == "rename":
            await cmd_rename(session, config, args.device_id, args.name)


def main():
    parser = argparse.ArgumentParser(
        description="Maveo CLI",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Credentials priority: MAVEO_EMAIL/MAVEO_PASSWORD env vars"
            " → OS keychain (configure) → interactive prompt"
        ),
    )
    parser.add_argument(
        "--region", choices=["EU", "US"], default="EU",
        help="API region (default: EU)",
    )

    parser.add_argument(
        "--local", metavar="HOST[:PORT]",
        help="Use this MQTT broker instead of the Maveo cloud (default port: 1883)."
             f" Works with: {', '.join(LOCAL_COMMANDS)}. See docs/local-mode.md",
    )
    parser.add_argument(
        "--local-user", metavar="NAME",
        help="User name for the local broker, if it asks for one. The password comes"
             " from MAVEO_LOCAL_PASSWORD or a prompt",
    )

    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("configure",    help="Save credentials to the OS keychain")
    sub.add_parser("logout",       help="Remove credentials from the OS keychain")
    sub.add_parser("login",        help="Test login and show identity info")
    p = sub.add_parser("devices",  help="List all devices")
    p.add_argument("--listen", type=float, default=120.0, metavar="SECS",
                   help="With --local, seconds to listen for sticks (default: 120)")
    sub.add_parser("firebase-token", help="Get a Firebase Installation auth token (Maveo app project)")
    sub.add_parser("firebase-rc",  help="Fetch Firebase Remote Config (Maveo app project)")

    p = sub.add_parser("status",      help="Get device cloud status + session UUID")
    p.add_argument("device_id")

    p = sub.add_parser("guests",      help="List guest users for a device")
    p.add_argument("device_id")

    p = sub.add_parser("add-guest",   help="Create a guest user (ttl in seconds)")
    p.add_argument("device_id")
    p.add_argument("ttl", type=int)
    p.add_argument("--admin", action="store_true",
                   help="Grant admin rights (default: restricted/geofence)")

    p = sub.add_parser("edit-guest",  help="Edit a guest user (rights or name)")
    p.add_argument("device_id")
    p.add_argument("user_id")
    grp = p.add_mutually_exclusive_group()
    grp.add_argument("--admin",      action="store_true", help="Set rights to admin")
    grp.add_argument("--restricted", action="store_true", help="Set rights to restricted")
    p.add_argument("--name", metavar="NAME", help="Set nametag1")

    p = sub.add_parser("remove-guest", help="Remove a guest user")
    p.add_argument("device_id")
    p.add_argument("user_id")

    p = sub.add_parser("share-guest", help="Generate a shareable deep link for a guest user")
    p.add_argument("device_id")
    p.add_argument("user_id")
    p.add_argument("--name",      metavar="NAME",  default=None,
                   help="Garage display name (default: fetched from device)")
    p.add_argument("--location",  metavar="NAME",  default=None,
                   help="Location name (default: same as --name)")
    p.add_argument("--latitude",  type=float,      default=None,
                   help="GPS latitude (default: fetched from device)")
    p.add_argument("--longitude", type=float,      default=None,
                   help="GPS longitude (default: fetched from device)")

    p = sub.add_parser("decode-link", help="Decode (decrypt) a guest deep link URL")
    p.add_argument("url", help="The deeplink.marantec-cloud.de URL")

    p = sub.add_parser("info",        help="Query all IoT read commands and display device info")
    p.add_argument("device_id")

    p = sub.add_parser("bugreport",   help="Collect all device info into a pasteable bug report")
    p.add_argument("device_id", nargs="?", default=None,
                   help="Device ID to report on (default: all devices)")
    p.add_argument("--no-redact", action="store_true",
                   help="Include sensitive fields (serial, MAC, IP, GPS, session) in plain text")
    p.add_argument("--verbose", action="store_true",
                   help="Include raw JSON responses from the IoT layer")

    p = sub.add_parser("control",     help="Send IoT command to a device")
    p.add_argument("device_id")
    p.add_argument("action", choices=list(_ACTIONS))
    p.add_argument("--listen", type=float, default=5.0,
                   metavar="SECS", help="Seconds to listen for responses (default: 5)")

    p = sub.add_parser("raw",         help="Send a raw JSON payload to the device command topic")
    p.add_argument("device_id")
    p.add_argument("payload",         help='Raw JSON string, e.g. \'{"AtoS_g": 0}\'')
    p.add_argument("--listen", type=float, default=5.0,
                   metavar="SECS", help="Seconds to listen for responses (default: 5)")
    p.add_argument("--topic",         default=None,
                   metavar="TOPIC",   help="Override MQTT topic (default: {device_id}/cmd)")

    p = sub.add_parser("pro-customer", help="Get MaveoPro customer profile + devices")
    p.add_argument("--email", metavar="EMAIL",
                   help="Account email (default: uses stored/env credentials)")

    p = sub.add_parser("rename",      help="Rename a device")
    p.add_argument("device_id")
    p.add_argument("name")

    args = parser.parse_args()

    if args.local:
        try:
            asyncio.run(_run_local_command(args))
        except (LocalError, ConnectionError) as e:
            print(f"Local broker error: {e}", file=sys.stderr)
            sys.exit(1)
        except KeyboardInterrupt:
            print("Stopped.")
        return

    if args.command == "configure":
        cmd_configure()
        return
    if args.command == "logout":
        cmd_logout()
        return
    if args.command == "decode-link":
        cmd_decode_link(args.url)
        return
    if args.command == "firebase-token":
        cmd_firebase_token()
        return
    if args.command == "firebase-rc":
        cmd_firebase_rc()
        return

    try:
        asyncio.run(_run_cloud_command(args))
    except MaveoProError as e:
        print(f"MaveoPro error: {e}", file=sys.stderr)
        sys.exit(1)
    except AuthError as e:
        print(f"Auth error: {e}", file=sys.stderr)
        sys.exit(1)
    except APIError as e:
        print(f"API error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
