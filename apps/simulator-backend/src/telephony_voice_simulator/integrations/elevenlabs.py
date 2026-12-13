"""ElevenLabs Agents: hand Twilio calls to an agent, keep its settings in sync, read transcripts.

The simulator keeps its own Twilio numbers. A call is registered with ElevenLabs, which
answers with TwiML that streams the call to the agent; nothing is imported into the
ElevenLabs dashboard.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

import httpx

if TYPE_CHECKING:
    from elevenlabs.client import ElevenLabs

API_URL = "https://api.elevenlabs.io"
TIMEOUT_SECONDS = 10.0
DEFAULT_EVALUATION_MODEL = "gpt-6-luna"
# Pass as ``request_options`` on SDK calls: the SDK retries 429/5xx twice by default.
NO_RETRIES = {"max_retries": 0}


class ElevenLabsError(RuntimeError):
    """The ElevenLabs API was unreachable or refused the request."""


def api_key() -> str:
    key = os.environ.get("ELEVENLABS_API_KEY", "")
    if not key:
        raise ValueError("Set ELEVENLABS_API_KEY to use the synthetic customer")
    return key


def evaluation_model() -> str:
    """The OpenAI model ElevenLabs uses to judge tests and play the simulated dealership."""
    return os.environ.get("ELEVENLABS_EVALUATION_MODEL", "") or DEFAULT_EVALUATION_MODEL


@contextmanager
def sdk_client(key: str, *, timeout: float) -> Iterator[ElevenLabs]:
    """The official SDK client, for text-to-speech and speech-to-text, closed on exit.

    Imported on use because the SDK is slow to import.
    """
    from elevenlabs.client import ElevenLabs

    with httpx.Client(timeout=timeout, follow_redirects=False) as http:
        yield ElevenLabs(api_key=key, timeout=timeout, httpx_client=http)


def _headers() -> dict[str, str]:
    return {"xi-api-key": api_key()}


def _checked(response: httpx.Response) -> Any:
    if response.status_code >= 400:
        detail = response.text[:300]
        raise ElevenLabsError(f"ElevenLabs returned {response.status_code}: {detail}")
    return response.json() if response.content else None


async def register_call(
    *,
    agent_id: str,
    from_number: str,
    to_number: str,
    direction: str,
    user_id: str,
    dynamic_variables: dict[str, str],
    config_override: dict[str, Any] | None = None,
    branch_id: str | None = None,
    client: httpx.AsyncClient | None = None,
) -> str:
    """TwiML that connects this Twilio call to the agent.

    ``user_id`` is stored on the conversation, so its transcript can be found later.
    """
    body = {
        "agent_id": agent_id,
        "from_number": from_number,
        "to_number": to_number,
        "direction": direction,
        "conversation_initiation_client_data": {
            "user_id": user_id,
            "dynamic_variables": dynamic_variables,
        },
    }
    client_data = body["conversation_initiation_client_data"]
    if config_override:
        client_data["conversation_config_override"] = config_override
    if branch_id:
        client_data["branch_id"] = branch_id
    owned = client is None
    client = client or httpx.AsyncClient(timeout=TIMEOUT_SECONDS)
    try:
        response = await client.post(
            f"{API_URL}/v1/convai/twilio/register-call", json=body, headers=_headers()
        )
    except httpx.HTTPError as exc:
        raise ElevenLabsError(f"ElevenLabs request failed: {exc}") from exc
    finally:
        if owned:
            await client.aclose()
    if response.status_code >= 400:
        _checked(response)
    try:
        twiml = response.json()
    except ValueError:
        twiml = response.text
    if not isinstance(twiml, str) or "<Response" not in twiml:
        raise ElevenLabsError("ElevenLabs did not return TwiML for the call")
    return twiml


def _request(method: str, path: str, client: httpx.Client | None = None, **kwargs: Any) -> Any:
    owned = client is None
    client = client or httpx.Client(timeout=TIMEOUT_SECONDS)
    try:
        return _checked(client.request(method, f"{API_URL}{path}", headers=_headers(), **kwargs))
    except httpx.HTTPError as exc:
        raise ElevenLabsError(f"ElevenLabs request failed: {exc}") from exc
    finally:
        if owned:
            client.close()


def update_agent(
    agent_id: str,
    body: dict[str, Any],
    *,
    enable_versioning: bool = False,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """PATCH the agent's main branch; ``body`` holds ``conversation_config`` and/or
    ``platform_settings``. ``enable_versioning`` turns versioning on, which is permanent."""
    params = {"enable_versioning_if_not_enabled": "true"} if enable_versioning else None
    return _request("PATCH", f"/v1/convai/agents/{agent_id}", client, json=body, params=params)


def get_agent(agent_id: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    return _request("GET", f"/v1/convai/agents/{agent_id}", client)


def find_agent(name: str, *, client: httpx.Client | None = None) -> str | None:
    """The ID of the agent with exactly this name, if one exists."""
    listing = _request(
        "GET", "/v1/convai/agents", client, params={"search": name, "page_size": 100}
    )
    for agent in listing.get("agents") or []:
        if agent.get("name") == name:
            return agent["agent_id"]
    return None


def create_agent(name: str, body: dict[str, Any], *, client: httpx.Client | None = None) -> str:
    """Create an agent from ``conversation_config`` and ``platform_settings``; returns its ID."""
    return _request(
        "POST", "/v1/convai/agents/create", client, json={**body, "name": name}
    )["agent_id"]


def duplicate_agent(agent_id: str, name: str, *, client: httpx.Client | None = None) -> str:
    return _request(
        "POST", f"/v1/convai/agents/{agent_id}/duplicate", client, json={"name": name}
    )["agent_id"]


def find_branch(agent_id: str, name: str, *, client: httpx.Client | None = None) -> str | None:
    listing = _request("GET", f"/v1/convai/agents/{agent_id}/branches", client)
    for branch in listing.get("results") or []:
        if branch.get("name") == name and not branch.get("is_archived"):
            return branch["id"]
    return None


def create_branch(
    agent_id: str, name: str, parent_version_id: str, description: str,
    *, client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Branch from a version. The answer may be empty; find the branch by name after."""
    return _request(
        "POST", f"/v1/convai/agents/{agent_id}/branches", client,
        json={"name": name, "parent_version_id": parent_version_id, "description": description},
    )


def rebase_branch(agent_id: str, branch_id: str, *, client: httpx.Client | None = None) -> None:
    """Pull main into the branch as a new version, keeping the branch's own changes.

    A branch already level with main is left as it is.
    """
    try:
        _request(
            "POST", f"/v1/convai/agents/{agent_id}/branches/{branch_id}/rebase", client, json={}
        )
    except ElevenLabsError as exc:
        if "branch_already_up_to_date" not in str(exc):
            raise


def branch_version(agent_id: str, branch_id: str, *, client: httpx.Client | None = None) -> str:
    """The version at the tip of the branch."""
    agent = _request(
        "GET", f"/v1/convai/agents/{agent_id}", client, params={"branch_id": branch_id}
    )
    return agent["version_id"]


def find_conversation(
    agent_id: str, user_id: str, *, client: httpx.Client | None = None
) -> dict[str, Any] | None:
    """The agent's conversation registered with ``user_id``, if ElevenLabs has logged it."""
    listing = _request(
        "GET",
        "/v1/convai/conversations",
        client,
        params={"agent_id": agent_id, "user_id": user_id, "page_size": 1},
    )
    conversations = listing.get("conversations") or []
    return conversations[0] if conversations else None


def get_conversation(conversation_id: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    return _request("GET", f"/v1/convai/conversations/{conversation_id}", client)


def find_test(name: str, *, client: httpx.Client | None = None) -> str | None:
    """The ID of the test with exactly this name, if one exists."""
    listing = _request(
        "GET", "/v1/convai/agent-testing", client, params={"search": name, "page_size": 100}
    )
    for test in listing.get("tests") or []:
        if test.get("name") == name:
            return test["id"]
    return None


def save_test(body: dict[str, Any], *, client: httpx.Client | None = None) -> str:
    """Create the test named ``body["name"]``, or replace the one that already has that name."""
    test_id = find_test(body["name"], client=client)
    if test_id:
        _request("PUT", f"/v1/convai/agent-testing/{test_id}", client, json=body)
        return test_id
    return _request("POST", "/v1/convai/agent-testing/create", client, json=body)["id"]


def run_tests(
    agent_id: str,
    test_ids: list[str],
    *,
    repeat: int = 1,
    branch_id: str | None = None,
    client: httpx.Client | None = None,
) -> str:
    """Start the tests on the agent (on ``branch_id`` when given) and return the invocation ID."""
    body: dict[str, Any] = {"tests": [{"test_id": t} for t in test_ids], "repeat_count": repeat}
    if branch_id:
        body["branch_id"] = branch_id
    result = _request("POST", f"/v1/convai/agents/{agent_id}/run-tests", client, json=body)
    return result["id"]


def get_invocation(invocation_id: str, *, client: httpx.Client | None = None) -> dict[str, Any]:
    return _request("GET", f"/v1/convai/test-invocations/{invocation_id}", client)
