"""Constants for the Maveo integration."""

DOMAIN = "maveo"

CONF_REFRESH_TOKEN = "refresh_token"

CONF_REGION = "region"

PLATFORMS = [
    "cover",
    "button",
    "light",
    "binary_sensor",
    "sensor",
    "device_tracker",
    "camera",
]

# Poll intervals (seconds)
DEVICE_POLL_INTERVAL = 30
DOOR_POLL_INTERVAL = 2  # while the door moves
GUEST_POLL_INTERVAL = 60
ACCOUNT_POLL_INTERVAL = 600

# Service names
SERVICE_CREATE_GUEST = "create_guest"
SERVICE_REMOVE_GUEST = "remove_guest"
