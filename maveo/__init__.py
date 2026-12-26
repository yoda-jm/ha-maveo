"""Maveo Python library, used by cli.py.

auth, client, config and iot are the integration's own files, in
custom_components/maveo/api/. Importing them as custom_components.maveo.api
would load Home Assistant, so this package also looks for its modules there.
Only firebase and maveopro, which the integration does not use, are here.
"""

from pathlib import Path

__path__.append(
    str(Path(__file__).resolve().parent.parent / "custom_components" / "maveo" / "api")
)

from .auth import AuthError, AuthResult, authenticate
from .client import (
                      DEVICE_ONLINE_STATES,
                      RIGHTS_ADMIN,
                      RIGHTS_RESTRICTED,
                      APIError,
                      Device,
                      DeviceStatus,
                      GuestUser,
                      MaveoClient,
                      decode_guest_link,
)
from .config import Config, Region, get_config
from .firebase import (
                      FirebaseError,
                      FirebaseToken,
                      fetch_remote_config,
                      get_installation_token,
)
from .iot import (
                      DOOR_CLOSED,
                      DOOR_CLOSING,
                      DOOR_INTERMEDIATE_CLOSED,
                      DOOR_INTERMEDIATE_OPEN,
                      DOOR_OPEN,
                      DOOR_OPENING,
                      DOOR_POSITION_NAMES,
                      DOOR_STOPPED,
                      Command,
                      MaveoIoTClient,
)
from .maveopro import MaveoProClient, MaveoProCustomer, MaveoProDevice, MaveoProError

__all__ = [
                      "DEVICE_ONLINE_STATES",
                      "DOOR_CLOSED",
                      "DOOR_CLOSING",
                      "DOOR_INTERMEDIATE_CLOSED",
                      "DOOR_INTERMEDIATE_OPEN",
                      "DOOR_OPEN",
                      "DOOR_OPENING",
                      "DOOR_POSITION_NAMES",
                      "DOOR_STOPPED",
                      "RIGHTS_ADMIN",
                      "RIGHTS_RESTRICTED",
                      "APIError",
                      "AuthError",
                      "AuthResult",
                      "Command",
                      "Config",
                      "Device",
                      "DeviceStatus",
                      "FirebaseError",
                      "FirebaseToken",
                      "GuestUser",
                      "MaveoClient",
                      "MaveoIoTClient",
                      "MaveoProClient",
                      "MaveoProCustomer",
                      "MaveoProDevice",
                      "MaveoProError",
                      "Region",
                      "authenticate",
                      "decode_guest_link",
                      "fetch_remote_config",
                      "get_config",
                      "get_installation_token",
]
