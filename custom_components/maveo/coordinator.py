"""Device state coordinator — MQTT burst-poll every 30 s on a kept-open connection."""
from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed, HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .auth import AuthResult, InvalidCredentials, authenticate, refresh
from .client import APIError, MaveoClient
from .const import (
    ACCOUNT_POLL_INTERVAL,
    DEVICE_POLL_INTERVAL,
    DOMAIN,
    DOOR_POLL_INTERVAL,
)
from .door import MAX_TRAVEL, Direction, Move
from .errors import translated
from .iot import DOOR_CLOSING, DOOR_OPENING, Command, MaveoIoTClient
from .mqtt_link import MqttLink

_LOGGER = logging.getLogger(__name__)

# Read commands polled in order, with the key of the reply that answers each.
# The protocol has no request id: a reply is matched to its request by key.
_READ_COMMANDS = [
    (Command.VERSION,        "StoA_v"),
    (Command.LIGHT_READ,     "StoA_l_r"),
    (Command.SERIAL,         "StoA_serial"),
    (Command.NAME_READ,      "StoA_name_r"),
    (Command.TTC_READ,       "StoA_ttc_r"),
    (Command.BUZZER_READ,    "StoA_buzzer_r"),
    (Command.GPS_READ,       "StoA_gps"),
    (Command.WIFI_READ,      "StoA_wifi_ap"),
    (Command.IME_LEARN_READ, "StoA_ime_learn"),
]

# How long to wait for the reply to one read command.
_REPLY_TIMEOUT = 3.0

# On a new connection the stick of #15 answered only about 20 s after the
# connect (another stick, measured 17 December 2026, answered within 1 s); the door status is asked again every
# _STATUS_RESEND_INTERVAL until _FIRST_STATUS_TIMEOUT.
_FIRST_STATUS_TIMEOUT = 30.0
_STATUS_RESEND_INTERVAL = 5.0

# Most packets read while waiting for the door status: a BlueFi stick sends
# a state dump before it.
_MAX_STATUS_PACKETS = 15

# Packets the stick published on its own since the last exchange are read
# first; each read waits at most this long.
_DRAIN_TIMEOUT = 0.05

# Polls in a row without a door status before the device shows offline.
# Until then the last known values are kept (#14).
_MISSED_POLLS_BEFORE_OFFLINE = 3

# Time left to the stick to act on a command before reading its state.
_AFTER_COMMAND_DELAY = 2.0

_POLL = timedelta(seconds=DEVICE_POLL_INTERVAL)
_DOOR_POLL = timedelta(seconds=DOOR_POLL_INTERVAL)
# How long to look for the door to start moving after a command.
_MOVE_START_WINDOW = timedelta(seconds=20)
_MOVES = {
    Command.GARAGE_OPEN["AtoS_g"]: (Direction.OPEN, DOOR_OPENING),
    Command.GARAGE_CLOSE["AtoS_g"]: (Direction.CLOSE, DOOR_CLOSING),
}

# Readings of the indoor sensor, dropped when the sensor is no longer paired.
_HT_READINGS = (
    "ht_temperature", "ht_humidity", "ht_battery", "ht_name",
    "ht_manufacturer", "ht_model", "ht_serial", "ht_firmware_rev",
    "ht_software_rev", "ht_hardware_rev", "ht_last_update",
)

_EMPTY: dict[str, Any] = {
    "online":              False,
    "is_bluefi":           None,
    "door_position":       None,
    "light_on":            None,
    "firmware":            None,
    "serial":              None,
    "device_name":         None,
    "ttc_minutes":         None,
    "buzzer_on":           None,
    "gps_lat":             None,
    "gps_lng":             None,
    "has_gps":             False,
    "wifi_ssid":           None,
    "wifi_ip":             None,
    "wifi_mac":            None,
    "wifi_rssi":           None,
    "ime_open":            None,
    "ime_close":           None,
    "ht_sensor_paired":    None,
    "ht_temperature":      None,
    "ht_humidity":         None,
    "ht_battery":          None,
    "ht_name":             None,
    "ht_manufacturer":     None,
    "ht_model":            None,
    "ht_serial":           None,
    "ht_firmware_rev":     None,
    "ht_software_rev":     None,
    "ht_hardware_rev":     None,
    "ht_last_update":      None,
    "weather_temperature": None,
    "weather_humidity":    None,
}


class _AccountAuth:
    """Renews the credentials the coordinators of one account share."""

    hass: HomeAssistant
    _entry: ConfigEntry

    def _edata(self) -> dict:
        return self.hass.data[DOMAIN][self._entry.entry_id]

    @staticmethod
    def _needs_refresh(auth: AuthResult) -> bool:
        expiry = auth.expiration
        if not expiry.tzinfo:
            expiry = expiry.replace(tzinfo=UTC)
        return expiry < datetime.now(UTC) + timedelta(minutes=10)

    async def _refresh_auth_if_needed(self) -> None:
        edata = self._edata()
        if not self._needs_refresh(edata["auth"]):
            return

        # The coordinators of one account share its login. Without the lock,
        # several of them notice the expiry on the same poll tick and each
        # runs a full Cognito login concurrently (#7).
        async with edata["auth_lock"]:
            # Another coordinator may have refreshed while this one waited.
            if not self._needs_refresh(edata["auth"]):
                return
            new_auth = await self._renew(edata)
            edata["auth"] = new_auth
            edata["client"] = MaveoClient(new_auth, edata["config"])

    async def _renew(self, edata: dict) -> AuthResult:
        """Renew with the refresh token; sign in with the password if rejected.

        Raises ConfigEntryAuthFailed, which starts Home Assistant's reauth
        flow, only when the password itself is rejected.
        """
        refresh_token = edata["auth"].refresh_token
        if refresh_token:
            _LOGGER.debug("Refreshing Maveo AWS credentials with the refresh token")
            try:
                return await self.hass.async_add_executor_job(
                    refresh, refresh_token, edata["config"]
                )
            except InvalidCredentials as err:
                _LOGGER.info("Maveo refresh token rejected (%s); signing in again", err)

        # Don't retry a password Cognito already rejected: each coordinator
        # would try it again, which can lock the account.
        if edata.get("password_rejected"):
            raise translated(
                ConfigEntryAuthFailed, "auth_failed", error="already rejected"
            )

        _LOGGER.debug("Signing in to Maveo with the password")
        try:
            return await self.hass.async_add_executor_job(
                authenticate, edata["email"], edata["password"], edata["config"]
            )
        except InvalidCredentials as err:
            edata["password_rejected"] = True
            raise translated(ConfigEntryAuthFailed, "auth_failed", err) from err


class MaveoDeviceCoordinator(_AccountAuth, DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for a single Maveo device — MQTT burst-poll."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, device_id: str) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"Maveo device {device_id}",
            update_interval=_POLL,
        )
        self._entry = entry
        self.device_id = device_id
        # Why the last MQTT poll failed, if it did; shown in diagnostics.
        self.last_mqtt_error: str | None = None
        # Polls in a row that got no door status.
        self.missed_polls = 0
        # The last open or close command, to time the door.
        self.last_move: Move | None = None
        # Until when only the door position is polled, every _DOOR_POLL.
        self._door_poll_until: datetime | None = None
        self._door_moving = False
        # The MQTT connection, kept open between polls and shared with commands.
        self.link = MqttLink(device_id)

    # ------------------------------------------------------------------
    # DataUpdateCoordinator
    # ------------------------------------------------------------------

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            await self._refresh_auth_if_needed()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            raise translated(UpdateFailed, "cloud_unreachable", err) from err

        edata = self._edata()
        door_only = self.data is not None and self.update_interval == _DOOR_POLL

        # The cloud "status" endpoint reports the last AWS IoT lifecycle event
        # (e.g. SERVER_INITIATED_DISCONNECT) and can claim the device is
        # disconnected while it still answers over MQTT. So we don't gate on it;
        # we probe the device directly and treat a real MQTT response as online.
        fresh: dict[str, Any] = {}
        try:
            fresh = await self._fetch_mqtt_state(
                edata["auth"], edata["config"], door_only
            )
        except Exception as err:  # noqa: BLE001 - device shows offline, poll continues
            _LOGGER.debug(
                "MQTT state fetch failed for %s: %s", self.device_id, err
            )
            self.last_mqtt_error = f"{type(err).__name__}: {err}"
        else:
            self.last_mqtt_error = None

        self._set_poll_interval(fresh.get("door_position"))
        if door_only and fresh.get("door_position") is None:
            # Back to the normal polls, which count the missed ones.
            return self.data
        return self._merge(fresh)

    def _set_poll_interval(self, position: int | None) -> None:
        """Poll the door quickly while it moves, or is about to."""
        now = dt_util.utcnow()
        moving = position in (DOOR_OPENING, DOOR_CLOSING)
        if position is None:
            self._door_poll_until = None
        elif moving and not self._door_moving:
            # Bounded, in case the stick keeps reporting a door in motion.
            self._door_poll_until = now + MAX_TRAVEL
        elif self._door_moving and not moving:
            self._door_poll_until = None
        self._door_moving = moving
        quick = self._door_poll_until is not None and now < self._door_poll_until
        self.update_interval = _DOOR_POLL if quick else _POLL

    def _merge(self, fresh: dict[str, Any]) -> dict[str, Any]:
        """Lay this poll's values over the last known ones.

        A read the stick did not answer keeps its last value instead of going
        unknown. A poll without a door status keeps the device online with
        its last values, until _MISSED_POLLS_BEFORE_OFFLINE polls in a row
        missed it (#14).
        """
        result = dict(_EMPTY)
        if self.data:
            result.update(self.data)
        result.update(fresh)
        if fresh.get("ht_sensor_paired") is False:
            for key in _HT_READINGS:
                result[key] = None

        if fresh.get("door_position") is not None:
            self.missed_polls = 0
            result["online"] = True
        else:
            self.missed_polls += 1
            was_online = bool(self.data and self.data.get("online"))
            result["online"] = (
                was_online and self.missed_polls < _MISSED_POLLS_BEFORE_OFFLINE
            )
            if result["online"]:
                _LOGGER.debug(
                    "No door status from %s (%d poll(s) in a row); keeping the "
                    "last known state",
                    self.device_id,
                    self.missed_polls,
                )
        self._log_change(result["online"])
        return result

    def _log_change(self, online: bool) -> None:
        """Log once when the stick stops answering, and once when it is back."""
        was_online = self.data["online"] if self.data else None
        if online and was_online is False:
            _LOGGER.info("Maveo stick %s answers again", self.device_id)
        elif not online and was_online is not False:
            _LOGGER.warning(
                "Maveo stick %s does not answer: %s",
                self.device_id,
                self.last_mqtt_error or "no reply to the status request",
            )

    async def _fetch_mqtt_state(
        self, auth: AuthResult, config, door_only: bool
    ) -> dict[str, Any]:
        async with self.link.lock:
            iot, new = await self.link.acquire(auth, config)
            try:
                return await self._poll(iot, new, door_only)
            except Exception:
                await self.link.drop()
                raise

    async def _poll(
        self, iot: MaveoIoTClient, new: bool, door_only: bool
    ) -> dict[str, Any]:
        updates: dict[str, Any] = {}
        await _drain(iot, updates)
        await _read_status(iot, updates, patient=new)
        if "is_bluefi" not in updates:
            # No door status: the stick is not answering. Don't wait
            # 3 s more for each read; the last known values are kept.
            return updates
        if door_only:
            return updates

        for cmd, reply_key in _READ_COMMANDS:
            await _request(iot, cmd, reply_key, updates)

        # H+T sensor — detect presence first, then fetch readings if paired
        presence = await _request(
            iot, Command.SENSOR_PRESENCE, "StoA_sensor", updates,
            lambda d: d.get("command") == 0,
        )
        if presence is not None:
            paired = presence.get("StoA_sensor") == 0 and presence.get("error") == 0
            updates["ht_sensor_paired"] = paired
            if paired:
                # SENSOR_FULL returns readings + metadata in one shot, then a
                # {"state":9} packet, which is left unread.
                d = await _request(
                    iot, Command.SENSOR_FULL, "temperature_val", updates
                )
                if d is not None:
                    _store_ht_sensor(d, updates)

        # Outdoor weather — only meaningful with GPS coordinates
        if updates.get("has_gps"):
            weather_cmd = {
                "AtoS_weather": 0,
                "lat": updates["gps_lat"],
                "lng": updates["gps_lng"],
            }
            await _request(iot, weather_cmd, "StoA_weather", updates)

        return updates

    # ------------------------------------------------------------------
    # Command helper
    # ------------------------------------------------------------------

    async def async_send_command(self, command: dict) -> None:
        """Send an IoT command then schedule a coordinator refresh."""
        edata = self._edata()
        async with self.link.lock:
            iot, new = await self.link.acquire(edata["auth"], edata["config"])
            try:
                if new:
                    # The stick may not hear a new connection for about 20 s
                    # (#15): wait until it answers before sending.
                    status: dict[str, Any] = {}
                    await _read_status(iot, status, patient=True)
                    if "is_bluefi" not in status:
                        raise translated(
                            HomeAssistantError, "stick_silent", device_id=self.device_id
                        )
                await iot.send(command)
            except HomeAssistantError:
                raise
            except Exception as err:
                await self.link.drop()
                raise translated(
                    HomeAssistantError, "command_failed", err, device_id=self.device_id
                ) from err

        if "AtoS_g" not in command:
            await asyncio.sleep(_AFTER_COMMAND_DELAY)
            self.update_interval = _POLL  # read everything, not only the door
            await self.async_request_refresh()
            return

        self._door_command_sent(command["AtoS_g"])
        await asyncio.sleep(_AFTER_COMMAND_DELAY)
        # Not async_request_refresh: it can wait 10 s after a recent command.
        await self.async_refresh()

    def _door_command_sent(self, value: int) -> None:
        now = dt_util.utcnow()
        if value in _MOVES:
            direction, moving = _MOVES[value]
            # A second press while the door moves must not restart the clock.
            if (self.data or {}).get("door_position") != moving:
                self.last_move = Move(direction, now)
        if value != Command.GARAGE_STOP["AtoS_g"]:
            self._door_poll_until = now + _MOVE_START_WINDOW
            self._door_moving = False
            self.update_interval = _DOOR_POLL

    async def async_shutdown(self) -> None:
        """Close the MQTT connection when the entry unloads."""
        await super().async_shutdown()
        await self.link.close()


class MaveoAccountCoordinator(_AccountAuth, DataUpdateCoordinator[set[str]]):
    """The ids of the account's sticks; reloads the entry when they change.

    A new stick then gets its entities without a restart. A stick must be
    missing from two polls in a row: one bad reply must not unload a door.
    Its device stays in the registry, where the user can delete it.
    """

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, device_ids: set[str]
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Maveo account",
            update_interval=timedelta(seconds=ACCOUNT_POLL_INTERVAL),
        )
        self._entry = entry
        self._loaded = device_ids
        self._missing: set[str] = set()
        self.data = device_ids

    async def _async_update_data(self) -> set[str]:
        try:
            await self._refresh_auth_if_needed()
        except ConfigEntryAuthFailed:
            raise
        except Exception as err:
            raise translated(UpdateFailed, "cloud_unreachable", err) from err
        try:
            devices = await self.hass.async_add_executor_job(
                self._edata()["client"].list_devices
            )
        except APIError as err:
            raise translated(UpdateFailed, "cloud_unreachable", err) from err

        current = {d.id for d in devices}
        missing = self._loaded - current
        added = current - self._loaded
        gone = missing & self._missing
        self._missing = missing
        if added or gone:
            _LOGGER.info(
                "The sticks of the Maveo account changed (added: %s, removed: %s); "
                "reloading",
                sorted(added),
                sorted(gone),
            )
            self.hass.config_entries.async_schedule_reload(self._entry.entry_id)
        return current


async def _drain(iot: MaveoIoTClient, updates: dict[str, Any]) -> None:
    """Store what the stick published on its own since the last exchange."""
    for _ in range(50):
        pkt = await iot.receive(timeout=_DRAIN_TIMEOUT)
        if pkt is None:
            return
        if isinstance(d := pkt.get("json"), dict):
            _store_reply(d, updates)


async def _read_status(
    iot: MaveoIoTClient, updates: dict[str, Any], *, patient: bool
) -> None:
    """Ask the door status and store it with the stick type (is_bluefi).

    A BlueFi stick sends a full state dump before StoA_s (which arrives
    last); a Connect stick sends only StoA_s. The stick type is told by
    whether any other packet comes first. `patient` is for a new connection:
    the request is sent again every _STATUS_RESEND_INTERVAL until
    _FIRST_STATUS_TIMEOUT. Leaves no "is_bluefi" if no status came.
    """
    await iot.send(Command.STATUS)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _FIRST_STATUS_TIMEOUT
    is_bluefi = False
    for _ in range(_MAX_STATUS_PACKETS):
        pkt = await iot.receive(
            timeout=_STATUS_RESEND_INTERVAL if patient else _REPLY_TIMEOUT
        )
        while pkt is None:
            _raise_if_closed(iot)
            if not patient or loop.time() >= deadline:
                return
            await iot.send(Command.STATUS)
            pkt = await iot.receive(
                timeout=min(_STATUS_RESEND_INTERVAL, max(0.0, deadline - loop.time()))
            )
        d = pkt.get("json")
        if not isinstance(d, dict):
            continue
        _store_reply(d, updates)
        if "StoA_s" in d:
            updates["is_bluefi"] = is_bluefi
            return
        is_bluefi = True


def _raise_if_closed(iot: MaveoIoTClient) -> None:
    """A receive that got nothing because the broker closed the connection."""
    if not iot.connected:
        raise ConnectionError("MQTT connection closed by the broker")


async def _request(
    iot: MaveoIoTClient,
    command: dict,
    reply_key: str,
    updates: dict[str, Any],
    match: Callable[[dict[str, Any]], bool] | None = None,
) -> dict[str, Any] | None:
    """Send a read command and wait for the packet that answers it.

    The stick also publishes some states on its own (StoA_s at each change of
    door state, StoA_l_r when the light changes). Every packet is stored by
    its key, so the latest value wins, and waiting stops at the reply whose
    key answers this command. Returns that reply, or None on timeout.
    """
    await iot.send(command)
    loop = asyncio.get_running_loop()
    deadline = loop.time() + _REPLY_TIMEOUT
    while (remaining := deadline - loop.time()) > 0:
        pkt = await iot.receive(timeout=remaining)
        if not pkt:
            _raise_if_closed(iot)
            return None
        d = pkt.get("json")
        if not isinstance(d, dict):
            continue
        _store_reply(d, updates)
        if reply_key in d and (match is None or match(d)):
            return d
    return None


def _store_reply(d: dict[str, Any], updates: dict[str, Any]) -> None:
    """Store the values a stick packet carries, whichever request it answers."""
    if "StoA_s" in d:
        updates["door_position"] = d["StoA_s"]
    if "StoA_v" in d:
        updates["firmware"] = d["StoA_v"]
    if d.get("StoA_l_r") is not None:
        updates["light_on"] = bool(d["StoA_l_r"])
    if "StoA_serial" in d:
        updates["serial"] = d["StoA_serial"]
    if "StoA_name_r" in d:
        updates["device_name"] = d["StoA_name_r"]
    if "StoA_ttc_r" in d:
        updates["ttc_minutes"] = d["StoA_ttc_r"]
    if d.get("StoA_buzzer_r") is not None:
        # Sent as a string: bool("0") would be True.
        updates["buzzer_on"] = str(d["StoA_buzzer_r"]) != "0"
    if d.get("StoA_gps") == 0 and d.get("lat") is not None:
        updates["gps_lat"] = d["lat"]
        updates["gps_lng"] = d.get("lng")
        updates["has_gps"] = True
    if "StoA_wifi_ap" in d:
        updates["wifi_ssid"] = d.get("ssid")
        updates["wifi_ip"] = d.get("ip")
        updates["wifi_mac"] = d.get("mac")
        updates["wifi_rssi"] = d.get("rssi")
    if "StoA_ime_learn" in d:
        updates["ime_open"] = bool(d.get("open"))
        updates["ime_close"] = bool(d.get("close"))
    if d.get("StoA_weather") == 0:
        if (temp := d.get("temperature")) is not None:
            updates["weather_temperature"] = temp / 100.0
        if (hum := d.get("humidity")) is not None:
            updates["weather_humidity"] = hum / 100.0


def _store_ht_sensor(d: dict[str, Any], updates: dict[str, Any]) -> None:
    """Store the indoor sensor readings and metadata of a SENSOR_FULL reply."""
    updates["ht_temperature"] = d["temperature_val"] / 100.0
    updates["ht_humidity"] = d["humidity_val"] / 100.0
    updates["ht_battery"] = d.get("battery_val")
    updates["ht_last_update"] = d.get("last_update")
    updates["ht_name"] = d.get("name") or None
    updates["ht_manufacturer"] = d.get("manufacturer") or None
    updates["ht_model"] = d.get("model") or None
    updates["ht_serial"] = d.get("serial_num") or None
    updates["ht_firmware_rev"] = d.get("firmware_rev") or None
    updates["ht_software_rev"] = d.get("software_rev") or None
    updates["ht_hardware_rev"] = d.get("hardware_rev") or None
