"""Start full-call audit recordings and download finished recordings."""

from __future__ import annotations

import asyncio
import contextlib
import os
import re
from xml.sax.saxutils import escape

from aiohttp import ClientSession, ClientTimeout, encode_basic_auth
from twilio.base.exceptions import TwilioException

from .sdk import async_rest_client, http_status
from .security import call_results_dir
from .state import call_is_deleted, call_store
from .twiml import public_url

RECORDING_DOWNLOAD_ATTEMPTS = 6
RECORDING_RETRY_DELAY_SECONDS = 1.5


def recording_status(result: dict) -> str:
    if result.get("started"):
        return "recording"
    if result.get("disabled"):
        return "disabled"
    return "failed"


def recording_media_url(recording_sid: str) -> str | None:
    """Build, rather than trust, the credentialed recording download URL."""
    account = os.environ.get("TWILIO_ACCOUNT_SID", "")
    if not account or not re.fullmatch(r"RE[a-fA-F0-9]{32}", recording_sid):
        return None
    return (
        f"https://api.twilio.com/2010-04-01/Accounts/{account}"
        f"/Recordings/{recording_sid}"
    )


def audit_recording_payload() -> dict[str, str]:
    """Arguments for the SDK's call recording create."""
    return {
        "recording_channels": "dual",
        "recording_track": "both",
        "recording_status_callback": public_url("/twilio/recording"),
        "recording_status_callback_method": "POST",
        "recording_status_callback_event": "completed absent",
    }


def full_call_recording_twiml() -> str:
    """``<Start><Recording>`` that records both tracks from answer, before any playback.

    A REST start from the answer webhook holds the TwiML response for its round trip,
    which adds silence before the callee's first audio; this starts with the response
    itself. The callback carries ``full_call=1`` because Twilio documents no
    ``RecordingSource`` value for this kind of recording.
    """
    callback = escape(public_url("/twilio/recording?full_call=1"))
    return (
        '<Start><Recording channels="dual" track="both" trim="do-not-trim" '
        f'recordingStatusCallback="{callback}" recordingStatusCallbackMethod="POST" '
        'recordingStatusCallbackEvent="completed absent"/></Start>'
    )


def _full_call_recording_enabled(to_number: str) -> bool:
    for number in call_store().list_provider_numbers(
        provider="twilio",
        managed_mode="amd",
    ):
        if number.phone_number == to_number:
            return number.configuration.get("record_full_calls") is True
    return os.environ.get("PSTN_RECORD_ALL_CALLS", "false").lower() in (
        "1",
        "true",
        "yes",
    )


async def start_audit_recording(call_sid: str, to_number: str = "", *, force: bool = False) -> dict:
    """Start the full-call audit recording while handling the answer webhook.

    ``force`` records regardless of the line's setting, for callers with their own opt-in.
    """
    if not force and not _full_call_recording_enabled(to_number):
        return {"started": False, "disabled": True, "error": "Recording disabled by configuration"}
    account = os.environ.get("TWILIO_ACCOUNT_SID", "")
    token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    if not account or not token:
        return {"started": False, "error": "Twilio credentials unavailable"}
    try:
        client = async_rest_client(account, token, timeout=2.5)
        try:
            response = await client.calls(call_sid).recordings.create_with_http_info_async(
                **audit_recording_payload()
            )
        finally:
            await client.http_client.close()
        return {
            "started": response.status_code in (200, 201),
            "http": response.status_code,
            "sid": response.data.sid,
            "status": response.data.status,
        }
    except TwilioException as exc:
        return {"started": False, "http": http_status(exc), "sid": None, "status": None}
    except Exception as exc:
        return {"started": False, "error": str(exc)[:160]}


async def download_recording(call: dict, url: str, recording_sid: str, kind: str) -> None:
    sid = call["call_sid"]
    if call_is_deleted(sid):
        return
    out_dir = call_results_dir(sid)
    authorization = encode_basic_auth(
        os.environ.get("TWILIO_ACCOUNT_SID", ""), os.environ.get("TWILIO_AUTH_TOKEN", "")
    )
    async with ClientSession(headers={"Authorization": authorization}, timeout=ClientTimeout(total=15)) as http:
        for attempt in range(RECORDING_DOWNLOAD_ATTEMPTS):
            await asyncio.sleep(RECORDING_RETRY_DELAY_SECONDS * attempt)
            with contextlib.suppress(Exception):
                async with http.get(url + ".wav") as resp:
                    if resp.status == 200:
                        audio = await resp.read()
                        if call_is_deleted(sid):
                            return
                        prefix = "full-call" if kind == "full_call" else "message"
                        path = out_dir / f"{prefix}-{recording_sid}.wav"
                        out_dir.mkdir(parents=True, exist_ok=True)
                        path.write_bytes(audio)
                        files = call.setdefault("recording_files", [])
                        if str(path) not in files:
                            files.append(str(path))
                        if kind == "message":
                            files = call.setdefault("analysis_recording_files", [])
                            if str(path) not in files:
                                files.append(str(path))
                        saved = call_store().upsert_recording(
                            recording_id=recording_sid,
                            call_id=sid,
                            provider="twilio",
                            kind=kind,
                            status="completed",
                            provider_url=url,
                            local_path=str(path),
                        )
                        if saved is None:
                            path.unlink(missing_ok=True)
                            with contextlib.suppress(OSError):
                                out_dir.rmdir()
                            return
                        print(f"[recording] {sid} → {path.name}")
                        return
    if call_is_deleted(sid):
        return
    call_store().upsert_recording(
        recording_id=recording_sid,
        call_id=sid,
        provider="twilio",
        kind=kind,
        status="download_failed",
        provider_url=url,
    )
    if kind == "full_call":
        call_store().upsert_incoming_call(
            call_id=sid,
            status=call.get("status", "completed"),
            recording_status="download_failed",
        )
    print(f"[recording] {sid} FAILED to download {url}")
