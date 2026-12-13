"""Twilio SDK clients set up to behave like the plain HTTP calls they replaced.

``_NO_ROUTING`` stops TWILIO_REGION / TWILIO_EDGE in the process environment from
moving requests off api.twilio.com: the SDK reads ``os.environ`` when given an empty
mapping and treats empty strings as unset. Neither HTTP client retries (``max_retries``
is left unset); callers that want retries already loop themselves.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from twilio.base.exceptions import TwilioException
from twilio.http.async_http_client import AsyncTwilioHttpClient
from twilio.http.http_client import TwilioHttpClient
from twilio.rest import Client


_NO_ROUTING = {"TWILIO_EDGE": "", "TWILIO_REGION": ""}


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
        environment=dict(_NO_ROUTING),
    )


def async_rest_client(account_sid: str, auth_token: str, *, timeout: float) -> Client:
    """Call from a running event loop; close with ``await client.http_client.close()``."""
    return Client(
        account_sid,
        auth_token,
        http_client=_TimedAsyncHttpClient(timeout=timeout),
        environment=dict(_NO_ROUTING),
    )


@contextmanager
def closing(client: Any) -> Iterator[Any]:
    """Use a sync client, then close its connection pool."""
    try:
        yield client
    finally:
        session = getattr(getattr(client, "http_client", None), "session", None)
        if session is not None:
            session.close()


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
