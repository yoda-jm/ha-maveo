"""Fake Maveo cloud services used at the network boundary.

- Cognito (user pool + identity pool) is a moto server on 127.0.0.1.
- The REST admin API is a local aiohttp server.
- The stick's MQTT-over-WebSocket endpoint is a local `websockets` server.
  aiohttp would refuse the handshake: the client sends the Host header twice
  (once from the URL, once among the SigV4 headers), which AWS IoT accepts.

The integration runs unpatched against them: boto3, requests and websockets
make real network calls, only to 127.0.0.1.

Adapted from the fakes written by Mark Wallsgrove (@markwallsgrove) in
https://github.com/yoda-jm/ha-maveo/pull/17, rewritten for the current
boto3/requests/websockets clients.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aiohttp import web
from websockets.asyncio.server import ServerConnection
from websockets.exceptions import ConnectionClosed

from custom_components.maveo import iot

AWS_REGION = "eu-central-1"
EMAIL = "owner@example.com"
PASSWORD = "Correct-horse-1"
DEVICE_ID = "1001"
DEVICE_NAME = "Garage"
IOT_HOSTNAME = "iot.maveo.test"


# Lifetime of the AWS credentials the identity pool hands out. AWS issues
# 1 h credentials; moto issues 90 s ones, which would make every poll log in.
CREDENTIALS_LIFETIME = timedelta(hours=1)


def issue_aws_lifetime_credentials(
    original: Callable[[Any, str], str],
) -> Callable[[Any, str], str]:
    """Wrap moto's GetCredentialsForIdentity to use CREDENTIALS_LIFETIME."""

    def get_credentials_for_identity(backend: Any, identity_id: str) -> str:
        response = json.loads(original(backend, identity_id))
        expiration = datetime.now(UTC) + CREDENTIALS_LIFETIME
        response["Credentials"]["Expiration"] = expiration.timestamp()
        return json.dumps(response)

    return get_credentials_for_identity


@dataclass(frozen=True)
class CognitoPool:
    endpoint_url: str
    user_pool_id: str
    client_id: str
    identity_pool_id: str

    def add_user(self, email: str, password: str = PASSWORD) -> None:
        self._idp().admin_create_user(
            UserPoolId=self.user_pool_id, Username=email, MessageAction="SUPPRESS"
        )
        self.set_password(email, password)

    def set_password(self, email: str, password: str) -> None:
        """Change the password, as the user would in the Maveo app."""
        self._idp().admin_set_user_password(
            UserPoolId=self.user_pool_id,
            Username=email,
            Password=password,
            Permanent=True,
        )

    def _idp(self) -> Any:
        return boto3.client(
            "cognito-idp", region_name=AWS_REGION, endpoint_url=self.endpoint_url
        )


def create_cognito_pool(endpoint_url: str) -> CognitoPool:
    """Create a user pool, app client, user and identity pool on moto."""
    idp = boto3.client("cognito-idp", region_name=AWS_REGION, endpoint_url=endpoint_url)
    pool_id = idp.create_user_pool(PoolName="maveo")["UserPool"]["Id"]
    client_id = idp.create_user_pool_client(
        UserPoolId=pool_id,
        ClientName="maveo-app",
        ExplicitAuthFlows=["ALLOW_USER_PASSWORD_AUTH", "ALLOW_REFRESH_TOKEN_AUTH"],
    )["UserPoolClient"]["ClientId"]
    identity = boto3.client(
        "cognito-identity", region_name=AWS_REGION, endpoint_url=endpoint_url
    )
    identity_pool_id = identity.create_identity_pool(
        IdentityPoolName="maveo",
        AllowUnauthenticatedIdentities=False,
        CognitoIdentityProviders=[
            {
                "ProviderName": f"cognito-idp.{AWS_REGION}.amazonaws.com/{pool_id}",
                "ClientId": client_id,
            }
        ],
    )["IdentityPoolId"]
    pool = CognitoPool(endpoint_url, pool_id, client_id, identity_pool_id)
    pool.add_user(EMAIL)
    return pool


@dataclass
class FakeMaveoApi:
    """In-memory state behind the fake REST admin endpoint.

    `fail_with` makes every call answer with that HTTP status, as when the
    Maveo cloud is down. `empty_as_204` answers an empty list with HTTP 204
    and no body, as the real cloud was seen to do for `list_device` (#11).
    """

    devices: list[dict[str, Any]] = field(
        default_factory=lambda: [
            {"id": DEVICE_ID, "name": DEVICE_NAME, "devicetype": 1}
        ]
    )
    guests: list[dict[str, str]] = field(default_factory=list)
    requests: list[dict[str, Any]] = field(default_factory=list)
    authorizations: list[str] = field(default_factory=list)
    fail_with: int | None = None
    # Answers every command with this body, as a proxy or a captive portal does.
    garbage: str | None = None
    empty_as_204: bool = False
    next_guest: int = 0

    def _list(self, items: list[Any]) -> web.Response:
        if self.empty_as_204 and not items:
            return web.Response(status=204)
        return web.json_response(items)

    async def handle(self, request: web.Request) -> web.Response:
        payload: dict[str, Any] = await request.json()
        self.requests.append(payload)
        self.authorizations.append(request.headers.get("Authorization", ""))
        if self.fail_with is not None:
            return web.Response(text="service unavailable", status=self.fail_with)
        command = payload["command"]
        if self.garbage is not None:
            return web.Response(
                text=self.garbage, status=201 if command == "add_user" else 200
            )
        if command in ("edit", "set_device_name"):
            return web.json_response({})
        if command == "list_device":
            return self._list(self.devices)
        if command == "status":
            return web.json_response(
                {"device": "CONNECTED", "mobile": "", "session": "session-0001"}
            )
        if command == "list_user":
            return self._list(self.guests)
        if command == "add_user":
            self.next_guest += 1
            guest = {
                "userid": f"guest-{self.next_guest:04d}-0000-0000-000000000000",
                "token": f"token{self.next_guest:04d}",
                "rights": str(payload["rights"]),
                "ttl": "4102444800",
                "nametag1": "",
                "nametag2": "",
                "nametag3": "",
            }
            self.guests.append(guest)
            return web.json_response(guest, status=201)
        if command == "remove_user":
            self.guests = [g for g in self.guests if g["userid"] != payload["userid"]]
            return web.json_response({})
        return web.Response(text="unknown command", status=400)

    def commands(self) -> list[str]:
        return [r["command"] for r in self.requests]


# Replies of a Connect stick (no H+T sensor) to the coordinator's read commands.
STICK_REPLIES: dict[str, dict[str, Any]] = {
    "AtoS_s": {"StoA_s": 4},
    "AtoS_v": {"StoA_v": "1.2.0"},
    "AtoS_l_r": {"StoA_l_r": 1},
    "AtoS_get_serial": {"StoA_serial": "SN0001"},
    "AtoS_name_r": {"StoA_name_r": DEVICE_NAME},
    "AtoS_ttc_r": {"StoA_ttc_r": 5},
    "AtoS_buzzer_r": {"StoA_buzzer_r": 0},
    "AtoS_gps_req": {"StoA_gps": 0, "lat": 51.5, "lng": -0.12},
    "AtoS_wifi_ap": {
        "StoA_wifi_ap": 0, "ssid": "home", "ip": "192.168.0.50", "mac": "aa:bb", "rssi": -61, "error": 0,
    },
    "AtoS_req_ime_learn": {"StoA_ime_learn": 0, "open": 1, "close": 0},
    "AtoS_sensor": {"StoA_sensor": 0, "command": 0, "error": 2},
    "AtoS_weather": {"StoA_weather": 0, "temperature": 1234, "humidity": 5600},
}


# H+T sensor readings and metadata, as sent in reply to Command.SENSOR_FULL.
HT_SENSOR_REPLY: dict[str, Any] = {
    "StoA_sensor": 0,
    "temperature_val": 2150,
    "humidity_val": 4520,
    "battery_val": 87,
    "last_update": 1700000000,
    "name": "Hall",
    "manufacturer": "Marantec",
    "model": "HT-1",
    "serial_num": "HT0001",
    "firmware_rev": "1.0",
    "software_rev": "",
    "hardware_rev": "A",
}


class FakeStick:
    """A garage stick reachable over MQTT-over-WebSocket.

    `replies` maps a command key to the stick's answer; remove a key to make
    the stick stay silent on that command. `bluefi` sends a state dump before
    the door status, as a BlueFi stick does. `ht_sensor` answers the indoor
    sensor commands as a paired sensor. `pushes` maps a command key to
    messages the stick sends on its own just before answering it, as it does
    with StoA_s at each change of door state. `reachable=False` makes the WebSocket
    handshake fail, as when AWS IoT is unreachable. `connack_code` is the MQTT
    CONNACK return code (0 = accepted). `disconnect()` closes the open
    connections from the broker side, as AWS IoT does when another client
    connects with the same client id.

    Commands are only recorded: nothing here moves a real door.
    """

    def __init__(self) -> None:
        self.replies = dict(STICK_REPLIES)
        self.commands: list[dict[str, Any]] = []
        self.client_ids: list[str] = []
        self.connect_headers: list[dict[str, str]] = []
        self.reachable = True
        self.connack_code = 0
        self.bluefi = False
        self.ht_sensor: dict[str, Any] | None = None
        self.pushes: dict[str, list[dict[str, Any]]] = {}
        self.connections: set[ServerConnection] = set()
        self.pings = 0
        # Most connections open at the same time.
        self.max_concurrent = 0

    async def disconnect(self) -> None:
        for ws in list(self.connections):
            await ws.close()

    async def publish(self, message: dict[str, Any]) -> None:
        """Send a state on the stick's own initiative, between polls."""
        for ws in list(self.connections):
            await ws.send(
                iot._mqtt_publish_packet(f"{DEVICE_ID}/rsp", json.dumps(message).encode())
            )

    def process_request(self, connection: ServerConnection, request: Any) -> Any:
        """Refuse the WebSocket handshake while the stick is unreachable."""
        if not self.reachable:
            return connection.respond(503, "IoT endpoint unreachable\n")
        self.connect_headers.append(dict(request.headers.raw_items()))
        return None

    async def handle(self, ws: ServerConnection) -> None:
        self.connections.add(ws)
        self.max_concurrent = max(self.max_concurrent, len(self.connections))
        try:
            async for data in ws:
                if not isinstance(data, bytes):
                    return
                for reply in self._replies_to(data):
                    await ws.send(reply)
        except ConnectionClosed:
            pass
        finally:
            self.connections.discard(ws)

    def _replies_to(self, data: bytes) -> list[bytes]:
        packet_type = data[0] >> 4
        if packet_type == 1:  # CONNECT
            self.client_ids.append(_connect_client_id(data))
            return [bytes([0x20, 0x02, 0x00, self.connack_code])]
        if packet_type == 8:  # SUBSCRIBE
            return [b"\x90\x03\x00\x01\x00"]
        if packet_type == 12:  # PINGREQ
            self.pings += 1
            return [b"\xd0\x00"]
        if packet_type == 3:  # PUBLISH
            packet = iot._parse_mqtt_packet(data)
            device_id = packet["topic"].split("/")[0]
            command: dict[str, Any] = packet["json"]
            self.commands.append(command)
            pushed = [m for key, msgs in self.pushes.items() if key in command for m in msgs]
            return [
                iot._mqtt_publish_packet(f"{device_id}/rsp", json.dumps(r).encode())
                for r in pushed + self._answer(command)
            ]
        return []

    def _answer(self, command: dict[str, Any]) -> list[dict[str, Any]]:
        if self.bluefi and "AtoS_s" in command and "AtoS_s" in self.replies:
            return [{"StoA_l_r": 1}, {"StoA_buzzer_r": 0}, self.replies["AtoS_s"]]
        if self.ht_sensor is not None and "AtoS_sensor" in command:
            if command.get("command") == 0:
                return [{"StoA_sensor": 0, "command": 0, "error": 0}]
            if command.get("command") == 8:
                return [self.ht_sensor, {"state": 9}]
        for key, reply in self.replies.items():
            if key in command:
                return [reply]
        return []


def _connect_client_id(data: bytes) -> str:
    """Client ID of an MQTT 3.1.1 CONNECT packet."""
    _, rl_size = iot._decode_remaining_length(data)
    # Fixed header, then 10 bytes of variable header (protocol name, level,
    # flags, keep-alive), then the length-prefixed client ID.
    start = 1 + rl_size + 10
    length = int.from_bytes(data[start : start + 2], "big")
    return data[start + 2 : start + 2 + length].decode()


def create_app(api: FakeMaveoApi) -> web.Application:
    app = web.Application()
    app.router.add_post("/admin", api.handle)
    return app
