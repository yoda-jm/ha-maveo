"""AWS Cognito authentication for Maveo."""

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

import boto3
from botocore.exceptions import BotoCoreError, ClientError

from .config import Config

# Cognito error codes meaning the password or refresh token was not accepted.
_REJECTED_CODES = frozenset({"NotAuthorizedException", "UserNotFoundException"})


@dataclass
class AuthResult:
    """All credentials returned after a successful login."""
    access_token: str
    id_token: str
    refresh_token: str
    identity_id: str       # Used as "owner" in API calls
    access_key_id: str     # AWS credentials for IoT SigV4
    secret_key: str
    session_token: str
    expiration: datetime


class AuthError(Exception):
    pass


class InvalidCredentials(AuthError):
    """Cognito rejected the password or the refresh token."""


def authenticate(username: str, password: str, config: Config) -> AuthResult:
    """
    Full Maveo authentication flow:
    1. Cognito USER_PASSWORD_AUTH -> tokens
    2. Cognito Identity Pool -> identity_id + AWS credentials
    """
    tokens = _initiate_auth(
        config, "USER_PASSWORD_AUTH", {"USERNAME": username, "PASSWORD": password}
    )
    return _federate(tokens, tokens.get("RefreshToken", ""), config)


def refresh(refresh_token: str, config: Config) -> AuthResult:
    """
    Renew the credentials without the password:
    1. Cognito REFRESH_TOKEN_AUTH -> new ID and access tokens
    2. Cognito Identity Pool -> identity_id + AWS credentials

    Raises InvalidCredentials when the refresh token has expired or was
    revoked; sign in again with authenticate() then.
    """
    tokens = _initiate_auth(
        config, "REFRESH_TOKEN_AUTH", {"REFRESH_TOKEN": refresh_token}
    )
    # Cognito does not rotate the refresh token unless rotation is enabled.
    return _federate(tokens, tokens.get("RefreshToken") or refresh_token, config)


def _initiate_auth(
    config: Config,
    flow: Literal["USER_PASSWORD_AUTH", "REFRESH_TOKEN_AUTH"],
    parameters: dict[str, str],
) -> dict[str, Any]:
    cognito_idp = boto3.client(
        "cognito-idp",
        region_name=config.aws_region,
        endpoint_url=config.cognito_endpoint_url,
    )

    try:
        response = cognito_idp.initiate_auth(
            ClientId=config.client_id,
            AuthFlow=flow,
            AuthParameters=parameters,
        )
    except ClientError as e:
        error = e.response["Error"]
        cls = InvalidCredentials if error["Code"] in _REJECTED_CODES else AuthError
        raise cls(f"Login failed: {error['Message']}") from e
    except BotoCoreError as e:  # Cognito was not reached
        raise AuthError(f"Login failed: {e}") from e

    if "AuthenticationResult" not in response:
        raise AuthError(f"Unexpected challenge: {response.get('ChallengeName')}")

    return dict(response["AuthenticationResult"])


def _federate(tokens: dict[str, Any], refresh_token: str, config: Config) -> AuthResult:
    """Exchange the ID token for federated AWS credentials."""
    id_token = tokens["IdToken"]
    cognito_identity = boto3.client(
        "cognito-identity",
        region_name=config.aws_region,
        endpoint_url=config.cognito_endpoint_url,
    )
    user_pool_provider = (
        f"cognito-idp.{config.aws_region}.amazonaws.com/{config.user_pool_id}"
    )
    logins = {user_pool_provider: id_token}

    try:
        identity_resp = cognito_identity.get_id(
            IdentityPoolId=config.identity_pool_id,
            Logins=logins,
        )
        identity_id = identity_resp["IdentityId"]

        creds_resp = cognito_identity.get_credentials_for_identity(
            IdentityId=identity_id,
            Logins=logins,
        )
    except ClientError as e:
        raise AuthError(
            f"Failed to get AWS credentials: {e.response['Error']['Message']}"
        ) from e
    except BotoCoreError as e:
        raise AuthError(f"Failed to get AWS credentials: {e}") from e

    creds = creds_resp["Credentials"]
    return AuthResult(
        access_token=tokens["AccessToken"],
        id_token=id_token,
        refresh_token=refresh_token,
        identity_id=identity_id,
        access_key_id=creds["AccessKeyId"],
        secret_key=creds["SecretKey"],
        session_token=creds["SessionToken"],
        expiration=creds["Expiration"],
    )
