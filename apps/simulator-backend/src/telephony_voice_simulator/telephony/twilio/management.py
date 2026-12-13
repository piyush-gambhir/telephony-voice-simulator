"""Twilio account operations used by the private control plane.

Credentials stay in the environment. Only normalized number metadata is
returned to the service layer and persisted by the repository.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import aiohttp
from twilio.base import values
from twilio.base.exceptions import TwilioException
from twilio.rest import Client

from .sdk import async_rest_client, fields, http_status

TIMEOUT_SECONDS = 60


class TwilioManagementError(RuntimeError):
    """A Twilio management request failed."""


@asynccontextmanager
async def _client(credentials: tuple[str, str], action: str) -> AsyncIterator[Client]:
    """An SDK client; a request that gets no response raises ``TwilioManagementError``."""
    client = async_rest_client(*credentials, timeout=TIMEOUT_SECONDS)
    try:
        yield client
    except (aiohttp.ClientError, TimeoutError) as exc:
        raise TwilioManagementError(f"Twilio {action} failed (no response).") from exc
    finally:
        await client.http_client.close()


class TwilioNumberManager:
    def _credentials(self) -> tuple[str, str]:
        account_sid = os.environ.get("TWILIO_ACCOUNT_SID", "").strip()
        auth_token = os.environ.get("TWILIO_AUTH_TOKEN", "").strip()
        if not account_sid or not auth_token:
            raise TwilioManagementError(
                "Twilio credentials are not configured in the backend environment."
            )
        return account_sid, auth_token

    async def list_numbers(self) -> list[dict[str, Any]]:
        async with _client(self._credentials(), "number inventory request") as client:
            try:
                numbers = await client.incoming_phone_numbers.list_async(page_size=1000)
            except TwilioException as exc:
                raise TwilioManagementError(
                    f"Twilio number inventory request failed ({http_status(exc)})."
                ) from exc
        return [fields(number) for number in numbers]

    async def find_number(self, phone_number: str) -> dict[str, Any]:
        """The one account number matching an E.164 value; anything else is an error."""
        async with _client(self._credentials(), "number lookup") as client:
            try:
                matches = await client.incoming_phone_numbers.list_async(
                    phone_number=phone_number
                )
            except TwilioException as exc:
                raise TwilioManagementError(
                    f"Twilio number lookup failed ({http_status(exc)})."
                ) from exc
        if len(matches) != 1:
            raise TwilioManagementError(
                f"Expected one Twilio number matching {phone_number}, found {len(matches)}."
            )
        return fields(matches[0])

    async def update_number(
        self,
        provider_resource_id: str,
        *,
        friendly_name: str | None = None,
        voice_url: str | None = None,
        voice_method: str = "POST",
        status_callback: str | None = None,
        status_callback_method: str = "POST",
    ) -> dict[str, Any]:
        credentials = self._credentials()
        changes: dict[str, str] = {}
        if friendly_name is not None:
            changes["friendly_name"] = friendly_name
        if voice_url is not None:
            changes["voice_url"] = voice_url
            changes["voice_method"] = voice_method
        if status_callback is not None:
            changes["status_callback"] = status_callback
            changes["status_callback_method"] = status_callback_method
        if not changes:
            raise TwilioManagementError("No Twilio number changes were requested.")
        async with _client(credentials, "number update") as client:
            try:
                number = await client.incoming_phone_numbers(
                    provider_resource_id
                ).update_async(**changes)
            except TwilioException as exc:
                raise TwilioManagementError(
                    f"Twilio number update failed ({http_status(exc)})."
                ) from exc
        return fields(number)

    async def place_call(
        self, *, from_number: str, to_number: str, url: str, status_callback: str,
        send_digits: str = "",
    ) -> dict[str, Any]:
        """Start an outbound call from an account number; Twilio fetches ``url`` on answer.

        ``send_digits`` (Twilio syntax: digits, ``*``, ``#``, ``w`` for half a second) is
        keyed on answer before ``url`` runs, e.g. to pick an IVR menu option.
        """
        credentials = self._credentials()
        try:
            async with _client(credentials, "call request") as client:
                call = await client.calls.create_async(
                    from_=from_number, to=to_number, url=url, method="POST",
                    status_callback=status_callback, status_callback_method="POST",
                    send_digits=send_digits or values.unset,
                )
        except TwilioException as exc:
            raise TwilioManagementError(f"Twilio call request failed ({http_status(exc)}).") from exc
        return fields(call)
