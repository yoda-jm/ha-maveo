"""Shared fixtures: a moto Cognito server and local Maveo REST and MQTT servers.

Adapted from the fixtures written by Mark Wallsgrove (@markwallsgrove) in
https://github.com/yoda-jm/ha-maveo/pull/17.
"""

from __future__ import annotations

import dataclasses
from collections.abc import AsyncIterator, Iterator
from typing import Any

import pytest
from aiohttp import web
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from moto.cognitoidentity.models import CognitoIdentityBackend
from moto.core.base_backend import BackendDict
from moto.server import ThreadedMotoServer
from websockets.asyncio.server import serve

from custom_components.maveo import config as maveo_config
from custom_components.maveo import mqtt_link
from custom_components.maveo.const import DOMAIN

from .fakes import (
    AWS_REGION,
    EMAIL,
    IOT_HOSTNAME,
    PASSWORD,
    CognitoPool,
    FakeMaveoApi,
    FakeStick,
    create_app,
    create_cognito_pool,
    issue_aws_lifetime_credentials,
)

pytest_plugins = "pytest_homeassistant_custom_component"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/maveo in every test."""


@pytest.fixture(autouse=True)
def no_reconnect_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reconnect at once after the fake stick drops a connection.

    Tests drop connections a few milliseconds after they open, which the
    link would read as the stick displacing it and answer with a delay.
    test_mqtt_link.py puts the delay back.
    """
    monkeypatch.setattr(mqtt_link, "SHORT_LIVED_CONNECTION", 0.0)


@pytest.fixture
def cognito(
    monkeypatch: pytest.MonkeyPatch, socket_enabled: None
) -> Iterator[CognitoPool]:
    """A fresh moto Cognito server; HA's harness blocks sockets unless enabled."""
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.delenv("AWS_PROFILE", raising=False)
    monkeypatch.setattr(
        CognitoIdentityBackend,
        "get_credentials_for_identity",
        issue_aws_lifetime_credentials(
            CognitoIdentityBackend.get_credentials_for_identity
        ),
    )
    server = ThreadedMotoServer(ip_address="127.0.0.1", port=0, verbose=False)
    server.start()
    host, port = server.get_host_and_port()
    try:
        yield create_cognito_pool(f"http://{host}:{port}")
    finally:
        server.stop()
        BackendDict.reset()


@pytest.fixture
def maveo_api() -> FakeMaveoApi:
    return FakeMaveoApi()


@pytest.fixture
def stick() -> FakeStick:
    return FakeStick()


@pytest.fixture
async def maveo_server(
    socket_enabled: None, maveo_api: FakeMaveoApi
) -> AsyncIterator[str]:
    """Base URL of the local REST server."""
    runner = web.AppRunner(create_app(maveo_api))
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    assert runner.addresses
    host, port = runner.addresses[0][:2]
    try:
        yield f"http://{host}:{port}"
    finally:
        await runner.cleanup()


@pytest.fixture
async def stick_server(socket_enabled: None, stick: FakeStick) -> AsyncIterator[str]:
    """URL of the local MQTT-over-WebSocket endpoint of the fake stick."""
    async with serve(
        stick.handle,
        "127.0.0.1",
        0,
        subprotocols=["mqtt"],
        process_request=stick.process_request,
    ) as server:
        host, port = next(iter(server.sockets)).getsockname()[:2]
        yield f"ws://{host}:{port}/mqtt"


@pytest.fixture
def cloud(
    monkeypatch: pytest.MonkeyPatch,
    cognito: CognitoPool,
    maveo_api: FakeMaveoApi,
    maveo_server: str,
    stick_server: str,
) -> FakeMaveoApi:
    """Point the EU region at the fake Cognito, REST and MQTT servers."""
    eu = maveo_config.Region.EU
    configs: dict[Any, maveo_config.Config] = dict(maveo_config._CONFIGS)
    configs[eu] = dataclasses.replace(
        configs[eu],
        aws_region=AWS_REGION,
        client_id=cognito.client_id,
        user_pool_id=cognito.user_pool_id,
        identity_pool_id=cognito.identity_pool_id,
        api_admin_url=f"{maveo_server}/admin",
        api_user_url=f"{maveo_server}/user",
        iot_hostname=IOT_HOSTNAME,
        cognito_endpoint_url=cognito.endpoint_url,
        iot_url=stick_server,
    )
    monkeypatch.setattr(maveo_config, "_CONFIGS", configs)
    return maveo_api


async def add_entry_via_flow(
    hass: HomeAssistant, password: str = PASSWORD, email: str = EMAIL
) -> dict[str, Any]:
    """Run the user config flow the way the UI does."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {"email": email, "password": password, "region": "EU"},
    )
    await hass.async_block_till_done()
    return dict(result)


@pytest.fixture
async def entry(hass: HomeAssistant, cloud: FakeMaveoApi) -> ConfigEntry:
    """A Maveo entry created through the config flow and fully set up."""
    result = await add_entry_via_flow(hass)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    entries = hass.config_entries.async_entries(DOMAIN)
    assert len(entries) == 1
    return entries[0]
