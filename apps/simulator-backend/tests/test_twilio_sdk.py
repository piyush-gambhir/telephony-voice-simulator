"""The Twilio SDK calls send the same requests and map errors as the plain HTTP did."""

from urllib.parse import parse_qs

import httpx
import pytest
from conftest import _MockAsyncTwilioHttp
from twilio.rest import Client

from telephony_voice_simulator.telephony.twilio import management, recordings
from telephony_voice_simulator.telephony.twilio.hosted import grade as grade_hosted

NUMBER = {"sid": "PN1", "phone_number": "+14255550100", "friendly_name": "line",
          "voice_url": "https://old", "voice_method": "POST", "capabilities": {"voice": True}}


@pytest.fixture()
def async_twilio(monkeypatch):
    """Route the async SDK client to a handler; returns the list of requests seen."""
    seen: list[httpx.Request] = []

    def install(handler):
        def recorded(request):
            seen.append(request)
            return handler(request)

        def build(account, token, *, timeout):
            return Client(account, token, http_client=_MockAsyncTwilioHttp(recorded),
                          environment={})

        monkeypatch.setattr(management, "async_rest_client", build)
        monkeypatch.setattr(recordings, "async_rest_client", build)
        return seen

    monkeypatch.setenv("TWILIO_ACCOUNT_SID", "AC1")
    monkeypatch.setenv("TWILIO_AUTH_TOKEN", "token")
    return install


def _form(request: httpx.Request) -> dict[str, list[str]]:
    return parse_qs(request.content.decode())


async def test_list_numbers_follows_pages_and_returns_api_fields(async_twilio) -> None:
    def handler(request):
        if "Page=1" in str(request.url):
            return httpx.Response(200, json={"incoming_phone_numbers": [{**NUMBER, "sid": "PN2"}]})
        return httpx.Response(200, json={
            "incoming_phone_numbers": [NUMBER],
            "next_page_uri": "/2010-04-01/Accounts/AC1/IncomingPhoneNumbers.json?Page=1",
        })

    seen = async_twilio(handler)
    records = await management.TwilioNumberManager().list_numbers()
    assert [r["sid"] for r in records] == ["PN1", "PN2"]
    assert records[0]["voice_url"] == "https://old"
    assert records[0]["capabilities"] == {"voice": True}
    assert seen[0].url.params["PageSize"] == "1000"


async def test_failed_inventory_and_lookup_keep_their_messages(async_twilio) -> None:
    async_twilio(lambda _r: httpx.Response(500, json={"code": 20500, "message": "down"}))
    manager = management.TwilioNumberManager()
    with pytest.raises(management.TwilioManagementError, match=r"inventory request failed \(500\)"):
        await manager.list_numbers()
    with pytest.raises(management.TwilioManagementError, match=r"lookup failed \(500\)"):
        await manager.find_number("+14255550100")


async def test_update_number_sends_only_requested_fields(async_twilio) -> None:
    seen = async_twilio(lambda _r: httpx.Response(200, json={**NUMBER, "voice_url": "https://new"}))
    result = await management.TwilioNumberManager().update_number(
        "PN1", voice_url="https://new", status_callback=""
    )
    assert result["voice_url"] == "https://new"
    assert seen[0].url.path == "/2010-04-01/Accounts/AC1/IncomingPhoneNumbers/PN1.json"
    # An empty callback is sent, which is how a restore clears it.
    assert parse_qs(seen[0].content.decode(), keep_blank_values=True) == {
        "VoiceUrl": ["https://new"], "VoiceMethod": ["POST"], "StatusCallback": [""],
        "StatusCallbackMethod": ["POST"]}


async def test_place_call_maps_refusal_and_omits_empty_digits(async_twilio) -> None:
    seen = async_twilio(lambda _r: httpx.Response(201, json={"sid": "CA1"}))
    call = await management.TwilioNumberManager().place_call(
        from_number="+1", to_number="+2", url="https://u", status_callback="https://s"
    )
    assert call["sid"] == "CA1"
    assert "SendDigits" not in _form(seen[0])
    assert _form(seen[0])["From"] == ["+1"]

    async_twilio(lambda _r: httpx.Response(400, json={"code": 21211, "message": "bad"}))
    with pytest.raises(management.TwilioManagementError, match=r"call request failed \(400\)"):
        await management.TwilioNumberManager().place_call(
            from_number="+1", to_number="+2", url="https://u", status_callback="https://s"
        )


async def test_audit_recording_sends_the_same_form(async_twilio, monkeypatch) -> None:
    monkeypatch.setenv("PUBLIC_BASE_URL", "https://sim.example.com")
    seen = async_twilio(lambda _r: httpx.Response(201, json={"sid": "RE1", "status": "in-progress"}))
    result = await recordings.start_audit_recording("CA1", force=True)
    assert result == {"started": True, "http": 201, "sid": "RE1", "status": "in-progress"}
    assert seen[0].url.path == "/2010-04-01/Accounts/AC1/Calls/CA1/Recordings.json"
    assert _form(seen[0]) == {
        "RecordingChannels": ["dual"], "RecordingTrack": ["both"],
        "RecordingStatusCallback": ["https://sim.example.com/twilio/recording"],
        "RecordingStatusCallbackMethod": ["POST"],
        "RecordingStatusCallbackEvent": ["completed absent"],
    }

    async_twilio(lambda _r: httpx.Response(404, json={"code": 20404, "message": "gone"}))
    failed = await recordings.start_audit_recording("CA1", force=True)
    assert failed["started"] is False and failed["http"] == 404


def test_queue_retries_a_conflicting_write(twilio_sdk, monkeypatch) -> None:
    monkeypatch.setattr(grade_hosted, "_load_scenario", lambda name: {"name": name})
    writes: list[str | None] = []

    def handler(request):
        if request.method == "GET":
            return httpx.Response(200, json={"data": {"queue": []}, "revision": str(len(writes))})
        writes.append(request.headers.get("If-Match"))
        if len(writes) == 1:
            return httpx.Response(412, json={"code": 54103, "message": "revision mismatch"})
        return httpx.Response(200, json={})

    assert grade_hosted.queue_scenario(twilio_sdk(handler), "+1", "s1") == ["s1"]
    assert writes == ["0", "1"]


async def test_async_client_applies_its_timeout(monkeypatch) -> None:
    from twilio.http.async_http_client import AsyncTwilioHttpClient

    from telephony_voice_simulator.telephony.twilio import sdk

    seen = {}

    async def fake_request(self, method, url, **kwargs):
        seen.update(kwargs)

    monkeypatch.setattr(AsyncTwilioHttpClient, "request", fake_request)
    client = sdk.async_rest_client("AC1", "token", timeout=2.5)
    await client.http_client.request("GET", "https://api.twilio.com", timeout=None)
    await client.http_client.close()
    assert seen["timeout"] == 2.5


async def test_edge_and_region_in_the_environment_do_not_move_requests(monkeypatch) -> None:
    from twilio.http.async_http_client import AsyncTwilioHttpClient
    from twilio.http.http_client import TwilioHttpClient

    from telephony_voice_simulator.telephony.twilio import sdk

    monkeypatch.setenv("TWILIO_EDGE", "sydney")
    monkeypatch.setenv("TWILIO_REGION", "au1")
    urls: list[str] = []

    def record(self, method, url, **kwargs):
        urls.append(url)
        from twilio.http.response import Response

        return Response(201, '{"sid": "CA1"}')

    async def record_async(self, method, url, **kwargs):
        return record(self, method, url, **kwargs)

    monkeypatch.setattr(TwilioHttpClient, "request", record)
    monkeypatch.setattr(AsyncTwilioHttpClient, "request", record_async)
    sdk.rest_client("AC1", "token", timeout=5).calls.create(to="+1", from_="+2", url="https://u")
    client = sdk.async_rest_client("AC1", "token", timeout=5)
    await client.calls.create_async(to="+1", from_="+2", url="https://u")
    await client.http_client.close()
    assert urls == ["https://api.twilio.com/2010-04-01/Accounts/AC1/Calls.json"] * 2


def test_closing_closes_the_sync_session(monkeypatch) -> None:
    from telephony_voice_simulator.telephony.twilio import sdk

    client = sdk.rest_client("AC1", "token", timeout=5)
    closed = []
    monkeypatch.setattr(client.http_client.session, "close", lambda: closed.append(True))
    with sdk.closing(client):
        pass
    assert closed == [True]


async def test_list_numbers_without_a_response_is_a_management_error(async_twilio) -> None:
    import aiohttp

    def refuse(_request):
        raise aiohttp.ClientConnectionError("down")

    async_twilio(refuse)
    with pytest.raises(management.TwilioManagementError, match=r"inventory request failed \(no response\)"):
        await management.TwilioNumberManager().list_numbers()
