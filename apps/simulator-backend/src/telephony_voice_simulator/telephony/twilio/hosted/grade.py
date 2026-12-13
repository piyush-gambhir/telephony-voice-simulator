"""Control + grade the Twilio-hosted sim from your machine (creds only, no server).

``queue`` appends a scenario to the hosted machine's Sync queue. ``smoke`` places a
REAL outbound PSTN call from your Twilio number to the sim line, with a caller script
that imitates the agent (waits through the greeting+beep, then speaks a test message;
for gate scenarios, sends DTMF): a full carrier-loop validation of the machine without
involving the voice agent. ``grade_call_detail`` pulls the Sync call doc (scenario,
digits), downloads the recordings, and runs the same analyzer as server mode.

Functions raise ``ValueError`` (bad input or missing credentials), ``LookupError``
(unknown scenario or call), ``TwilioException`` (a Twilio request failed) and
``requests.RequestException`` / ``httpx.HTTPError`` (no response); the service layer
maps them.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from xml.sax.saxutils import escape

import httpx
import yaml
from twilio.base.exceptions import TwilioException
from twilio.rest import Client

from ....grading.analyze import analyze_call
from ....grading.checks import summarize_checks
from ....paths import ASSETS_DIR, RESULTS_DIR, SCENARIOS_DIR
from ..compile import CompiledScenario, compile_scenario
from ..sdk import fields, http_status, rest_client

PSTN_RESULTS_DIR = RESULTS_DIR / "pstn"
TIMEOUT_SECONDS = 60


Log = Callable[[str], None]


def _no_log(_line: str) -> None:
    return None


def twilio_client() -> tuple[Client, str]:
    """A client and the account SID; use the client inside ``with sdk.closing(client):``."""
    sid = os.environ.get("TWILIO_ACCOUNT_SID", "")
    token = os.environ.get("TWILIO_AUTH_TOKEN", "")
    if not sid or not token:
        raise ValueError("Set TWILIO_ACCOUNT_SID / TWILIO_AUTH_TOKEN")
    return rest_client(sid, token, timeout=TIMEOUT_SECONDS), sid


def _documents(client: Client):
    return client.sync.v1.services("default").documents


def _other_line(client: Client, account: str, number: str) -> str:
    """A voice-capable number on the account other than ``number``, to place the call from."""
    lines = client.api.v2010.accounts(account).incoming_phone_numbers.list(
        page_size=1000, limit=1000
    )
    for line in lines:
        if line.phone_number != number and (line.capabilities or {}).get("voice"):
            return str(line.phone_number)
    raise ValueError(f"the Twilio account has no other voice line to call {number} from")


def _load_scenario(name: str) -> dict:
    for path in SCENARIOS_DIR.glob("*.yaml"):
        raw = yaml.safe_load(path.read_text())
        if raw.get("name") == name:
            return raw
    raise LookupError(f"unknown scenario {name}")


def _apply_expected_voicemail_override(
    scenario: dict,
    expected_voicemail_message: str | None = None,
    allowed_identity_name: str | None = None,
) -> dict:
    """Let live-agent PSTN runs grade against a configured message.

    YAML scenarios carry a portable default fixture. Integrations can override
    it with the message configured for the agent under test.
    """
    expected = (
        expected_voicemail_message
        or os.environ.get("UAT_EXPECTED_VOICEMAIL_MESSAGE")
        or os.environ.get("EXPECTED_VOICEMAIL_MESSAGE")
    )
    if not expected:
        return scenario

    message_content = (scenario.get("expect") or {}).get("message_content")
    if not isinstance(message_content, dict):
        return scenario

    patched = dict(scenario)
    patched_expect = dict(scenario.get("expect") or {})
    patched_message = dict(message_content)
    patched_message["expected"] = expected
    if allowed_identity_name:
        patched_message["allowed_identity_name"] = allowed_identity_name
    patched_expect["message_content"] = patched_message
    patched["expect"] = patched_expect
    return patched


def queue_scenario(client: Client, number: str, scenario: str) -> list[str]:
    """Append a scenario to the number's hosted queue and return the new queue.

    Writes are conditional on the revision read; a conflicting write (409/412) retries.
    """
    _load_scenario(scenario)
    name = f"queue-{number}"
    documents = _documents(client)
    attempts = 5
    for attempt in range(attempts):
        try:
            doc = documents(name).fetch()
        except TwilioException:
            doc = None
        try:
            if doc is not None:
                data = dict(doc.data or {})
                data["queue"] = [*data.get("queue", []), scenario]
                documents(name).update(
                    data=data, ttl=86400, if_match=str(doc.revision or "")
                )
            else:
                data = {"queue": [scenario]}
                documents.create(unique_name=name, data=data, ttl=86400)
        except TwilioException as exc:
            if http_status(exc) in (409, 412) and attempt < attempts - 1:
                continue
            raise
        break
    return list(data["queue"])


def _caller_twiml(scenario: dict) -> str:
    """A caller leg that imitates the agent for this scenario."""
    machine = scenario["machine"]
    on_dtmf = machine.get("on_dtmf")
    if on_dtmf is not None:
        digit = "5"
        if isinstance(on_dtmf, dict) and on_dtmf.get("digits"):
            digit = str(on_dtmf["digits"][0])
        return (
            "<Response><Pause length='8'/>"
            f"<Play digits='{digit}'/>"
            "<Pause length='4'/><Say>Hello, can you hear me? This is a test caller.</Say>"
            "<Pause length='15'/><Hangup/></Response>"
        )
    try:
        import tempfile

        from ..compile import compile_scenario

        with tempfile.TemporaryDirectory() as tmp:
            compiled = compile_scenario(
                scenario,
                assets_dir=ASSETS_DIR,
                out_dir=Path(tmp),
            )
        total_audio = compiled.sequences["main"][0].audio_duration
    except Exception:
        total_audio = sum(
            float(s.get("wait", 0))
            + float((s.get("tone") or {}).get("duration", 0.5) if "tone" in s else 0)
            + (12.0 if "play" in s else 0)
            for s in machine.get("main", [])
        )
    pause = min(30, math.ceil(total_audio) + 1)
    expected = (scenario.get("expect", {}).get("message_content") or {}).get("expected")
    message = escape(
        expected
        or "Hello, this is a simulated agent message for the A M D simulator "
        "smoke test. Please call us back at your convenience. Goodbye."
    )
    return (
        f"<Response><Pause length='{pause}'/><Say>{message}</Say>"
        "<Pause length='2'/><Hangup/></Response>"
    )


def inbound_legs(client: Client, account: str, number: str, limit: int) -> list[dict]:
    """Recent calls to the sim number that the machine answered (inbound legs).

    ``date_created`` is a ``datetime``.
    """
    calls = client.api.v2010.accounts(account).calls.list(
        to=number, page_size=limit, limit=limit
    )
    return [fields(c) for c in calls if (c.direction or "").startswith("inbound")]


def smoke_call(
    client: Client,
    account: str,
    *,
    number: str,
    scenario: str,
    from_number: str,
    log: Log = _no_log,
) -> dict | None:
    """Queue the scenario, call the sim line, and grade the inbound leg it answered.

    Without ``from_number`` the call comes from another voice line on the same account.
    """
    raw = _load_scenario(scenario)
    from_number = from_number or _other_line(client, account, number)
    queue = queue_scenario(client, number, scenario)
    log(f"queued {scenario} on {number} (queue={queue})")
    calls = client.api.v2010.accounts(account).calls
    caller_sid = calls.create(to=number, from_=from_number, twiml=_caller_twiml(raw)).sid
    log(f"caller leg: {caller_sid}, waiting for completion")
    for _ in range(40):
        time.sleep(5)
        try:
            status = calls(caller_sid).fetch().status
        except TwilioException:
            status = None
        log(f"  status={status}")
        if status in ("completed", "failed", "busy", "no-answer", "canceled"):
            break
    log("waiting 20s for recording availability")
    time.sleep(20)
    inbound = inbound_legs(client, account, number, 5)
    if not inbound:
        raise LookupError("no inbound leg found at the sim number")
    return grade_call_detail(client, account, inbound[0]["sid"], log=log)


def _compiled(raw: dict, log: Log = _no_log) -> CompiledScenario | None:
    """Recompile the deployed program so a single message can be aligned to its marks.

    Only the returned marks are needed, so audio goes to a scratch directory and never
    replaces the assets a running PSTN server is serving.
    """
    try:
        with tempfile.TemporaryDirectory() as scratch:
            return compile_scenario(raw, assets_dir=ASSETS_DIR, out_dir=Path(scratch))
    except Exception as exc:
        log(f"could not compile {raw.get('name')}: {exc}")
        return None


def _recording_audio(client: Client, uri: str) -> httpx.Response:
    """Download a recording as WAV; the SDK decodes every response as text, so not via it."""
    return httpx.get(
        f"https://api.twilio.com{uri.replace('.json', '.wav')}",
        auth=(client.username, client.password),
        timeout=TIMEOUT_SECONDS,
    )


def grade_call_detail(
    client: Client,
    account: str,
    call_sid: str,
    *,
    expected_voicemail_message: str | None = None,
    allowed_identity_name: str | None = None,
    ignore_message_content: bool = False,
    log: Log = _no_log,
) -> dict | None:
    """Grade one sim-side leg and return the full call record, or None."""
    try:
        call_state = _documents(client)(f"call-{call_sid}").fetch().data
    except TwilioException:
        log(f"{call_sid}: no sim state doc (was this a sim call?)")
        return None
    out_dir = PSTN_RESULTS_DIR / call_sid
    out_dir.mkdir(parents=True, exist_ok=True)

    try:
        recordings = client.api.v2010.accounts(account).recordings.list(call_sid=call_sid)
    except TwilioException:
        recordings = []
    files: list[str] = []
    mailbox_files: list[str] = []
    recording_metadata: list[dict] = []
    for i, rec in enumerate(sorted(recordings, key=lambda r: r.date_created)):
        media = _recording_audio(client, rec.uri)
        if media.status_code == 200:
            source = str(rec.source or "unknown")
            safe_source = "".join(ch if ch.isalnum() else "-" for ch in source).strip("-").lower()
            path = out_dir / f"recording-{i}-{safe_source or 'unknown'}.wav"
            path.write_bytes(media.content)
            files.append(str(path))
            if source.lower() == "recordverb":
                mailbox_files.append(str(path))
            recording_metadata.append(
                {
                    "sid": rec.sid,
                    "source": source,
                    "channels": rec.channels,
                    "duration": rec.duration,
                    "file": str(path),
                }
            )
    call = {
        "call_sid": call_sid,
        "scenario": call_state.get("scenario"),
        "digits": call_state.get("digits", []),
        "recording_files": files,
        "analysis_recording_files": mailbox_files,
        "recordings": recording_metadata,
    }
    if expected_voicemail_message:
        call["expected_voicemail_message"] = expected_voicemail_message
    raw = _apply_expected_voicemail_override(
        _load_scenario(call["scenario"]),
        expected_voicemail_message=expected_voicemail_message,
        allowed_identity_name=allowed_identity_name,
    )
    if ignore_message_content:
        raw = dict(raw)
        raw["expect"] = dict(raw.get("expect") or {})
        raw["expect"].pop("message_content", None)
    analysis = analyze_call(call, raw, compiled=_compiled(raw, log))
    if not mailbox_files:
        for check in analysis["checks"]:
            if check["check"] in {"agent_spoke", "message_start_after", "message_content"}:
                check.update(passed=None, detail="no message recording downloaded")
        analysis["passed"] = summarize_checks(c["passed"] for c in analysis["checks"])
    call["analysis"] = analysis
    call["artifacts_dir"] = str(out_dir)
    (out_dir / "call.json").write_text(json.dumps(call, indent=2))
    return call
