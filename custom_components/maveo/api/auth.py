"""AWS Cognito authentication for Maveo.

Calls the JSON APIs of the Cognito user pool and identity pool directly: none
of the calls needs a signed request. Adapted from the client Mark Wallsgrove
(@markwallsgrove) wrote in https://github.com/markwallsgrove/ha-maveo.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

import aiohttp

from .config import Config

_TIMEOUT = aiohttp.ClientTimeout(total=15)

# Cognito error codes that only the user can fix, by signing in again.
_REJECTED_CODES = frozenset({
    "NotAuthorizedException",
    "PasswordResetRequiredException",
    "UserNotConfirmedException",
    "UserNotFoundException",
})


@dataclass
class AuthResult:
    """What a sign-in returns. The secrets stay out of repr(), so out of logs."""
    id_token: str = field(repr=False)
    refresh_token: str = field(repr=False)
    identity_id: str       # Used as "owner" in API calls
    access_key_id: str     # AWS credentials for IoT SigV4
    secret_key: str = field(repr=False)
    session_token: str = field(repr=False)
    expiration: datetime


class AuthError(Exception):
    pass


class InvalidCredentials(AuthError):
    """Cognito rejected the password or the refresh token."""


async def authenticate(
    session: aiohttp.ClientSession, username: str, password: str, config: Config
) -> AuthResult:
    """
    Full Maveo authentication flow:
    1. Cognito USER_PASSWORD_AUTH -> tokens
    2. Cognito Identity Pool -> identity_id + AWS credentials
    """
    tokens = await _initiate_auth(
        session,
        config,
        "USER_PASSWORD_AUTH",
        {"USERNAME": username, "PASSWORD": password},
    )
    return await _federate(session, tokens, tokens.get("RefreshToken", ""), config)


async def refresh(
    session: aiohttp.ClientSession, refresh_token: str, config: Config
) -> AuthResult:
    """
    Renew the credentials without the password:
    1. Cognito REFRESH_TOKEN_AUTH -> new ID and access tokens
    2. Cognito Identity Pool -> identity_id + AWS credentials

    Raises InvalidCredentials when the refresh token has expired or was
    revoked; sign in again with authenticate() then.
    """
    tokens = await _initiate_auth(
        session, config, "REFRESH_TOKEN_AUTH", {"REFRESH_TOKEN": refresh_token}
    )
    # Cognito does not rotate the refresh token unless rotation is enabled.
    new_token = tokens.get("RefreshToken") or refresh_token
    return await _federate(session, tokens, new_token, config)


async def _initiate_auth(
    session: aiohttp.ClientSession,
    config: Config,
    flow: str,
    parameters: Mapping[str, str],
) -> dict[str, Any]:
    response = await _call(
        session,
        config,
        "cognito-idp",
        "AWSCognitoIdentityProviderService.InitiateAuth",
        {"ClientId": config.client_id, "AuthFlow": flow, "AuthParameters": parameters},
    )
    if "AuthenticationResult" not in response:
        raise AuthError(f"Unexpected challenge: {response.get('ChallengeName')}")
    result: dict[str, Any] = response["AuthenticationResult"]
    return result


async def _federate(
    session: aiohttp.ClientSession,
    tokens: Mapping[str, Any],
    refresh_token: str,
    config: Config,
) -> AuthResult:
    """Exchange the ID token for federated AWS credentials."""
    id_token = tokens["IdToken"]
    provider = f"cognito-idp.{config.aws_region}.amazonaws.com/{config.user_pool_id}"
    logins = {provider: id_token}

    identity = await _call(
        session,
        config,
        "cognito-identity",
        "AWSCognitoIdentityService.GetId",
        {"IdentityPoolId": config.identity_pool_id, "Logins": logins},
    )
    identity_id = identity["IdentityId"]
    response = await _call(
        session,
        config,
        "cognito-identity",
        "AWSCognitoIdentityService.GetCredentialsForIdentity",
        {"IdentityId": identity_id, "Logins": logins},
    )
    creds = response["Credentials"]
    return AuthResult(
        id_token=id_token,
        refresh_token=refresh_token,
        identity_id=identity_id,
        access_key_id=creds["AccessKeyId"],
        secret_key=creds["SecretKey"],
        session_token=creds["SessionToken"],
        expiration=datetime.fromtimestamp(creds["Expiration"], UTC),
    )


async def _call(
    session: aiohttp.ClientSession,
    config: Config,
    service: str,
    target: str,
    body: Mapping[str, Any],
) -> dict[str, Any]:
    """Call an AWS JSON 1.1 API. The errors never quote the request or reply."""
    action = target.rpartition(".")[2]
    url = (
        config.cognito_endpoint_url
        or f"https://{service}.{config.aws_region}.amazonaws.com"
    )
    try:
        async with session.post(
            f"{url}/",
            data=json.dumps(body),
            headers={
                "Content-Type": "application/x-amz-json-1.1",
                "X-Amz-Target": target,
            },
            timeout=_TIMEOUT,
        ) as resp:
            status = resp.status
            content = await resp.read()
    except (aiohttp.ClientError, TimeoutError) as e:
        raise AuthError(f"{action} failed: {str(e) or type(e).__name__}") from e

    try:
        reply = json.loads(content)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise AuthError(f"{action} failed: unexpected reply (HTTP {status})")

    if status != 200:
        code = str(reply.get("__type", "")).rpartition("#")[2]
        message = reply.get("message") or reply.get("Message") or f"HTTP {status}"
        # Only the user pool judges the password and the refresh token.
        rejected = service == "cognito-idp" and code in _REJECTED_CODES
        cls = InvalidCredentials if rejected else AuthError
        raise cls(f"{action} failed: {message}")
    return reply
