"""Twilio SDK clients set up to behave like the plain HTTP calls they replaced.

``environment={}`` stops TWILIO_REGION / TWILIO_EDGE from moving requests off
api.twilio.com. Neither HTTP client retries (``max_retries`` is left unset); callers
that want retries already loop themselves.
"""

from __future__ import annotations

from typing import Any

from twilio.base.exceptions import TwilioException
from twilio.http.async_http_client import AsyncTwilioHttpClient
from twilio.http.http_client import TwilioHttpClient
from twilio.rest import Client


class _TimedAsyncHttpClient(AsyncTwilioHttpClient):
    """Applies the client timeout to every request; twilio 9.14 ignores it when async."""

    async def request(self, method: str, url: str, *args: Any, **kwargs: Any) -> Any:
        if kwargs.get("timeout") is None:
            kwargs["timeout"] = self.timeout
        return await super().request(method, url, *args, **kwargs)


def rest_client(account_sid: str, auth_token: str, *, timeout: float) -> Client:
    return Client(
        account_sid,
        auth_token,
        http_client=TwilioHttpClient(timeout=timeout),
        environment={},
    )


def async_rest_client(account_sid: str, auth_token: str, *, timeout: float) -> Client:
    """Call from a running event loop; close with ``await client.http_client.close()``."""
    return Client(
        account_sid,
        auth_token,
        http_client=_TimedAsyncHttpClient(timeout=timeout),
        environment={},
    )


def fields(resource: Any) -> dict[str, Any]:
    """A resource's API fields as a dict, the shape callers read before the SDK.

    The SDK parses dates into ``datetime`` and some counts into ``int``.
    """
    return {key: value for key, value in vars(resource).items() if not key.startswith("_")}


def http_status(exc: TwilioException) -> int | None:
    """The HTTP status behind an SDK error.

    Failed requests carry ``status``; a failed list page carries the response instead.
    """
    status = getattr(exc, "status", None)
    if isinstance(status, int):
        return status
    response = exc.args[1] if len(exc.args) > 1 else None
    return getattr(response, "status_code", None)
