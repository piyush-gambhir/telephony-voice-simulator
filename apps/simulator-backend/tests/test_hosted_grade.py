"""Hosted grading must not pass media expectations without downloaded message audio."""

import httpx
import pytest

from telephony_voice_simulator.telephony.twilio.hosted import grade as grade_hosted


def test_hosted_grade_without_message_audio_is_indeterminate(tmp_path, monkeypatch, twilio_sdk):
    monkeypatch.setattr(grade_hosted, 'PSTN_RESULTS_DIR', tmp_path)
    monkeypatch.setattr(grade_hosted, '_load_scenario', lambda _name: {
        'name': 'quiet', 'machine': {'main': [{'hold': 5}]}, 'expect': {'agent_spoke': False},
    })

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'sync.twilio.com':
            return httpx.Response(200, json={'data': {'scenario': 'quiet', 'digits': []}})
        return httpx.Response(200, json={'recordings': []})

    call = grade_hosted.grade_call_detail(twilio_sdk(handler), 'AC1', 'CA1')
    check = next(c for c in call['analysis']['checks'] if c['check'] == 'agent_spoke')
    assert check['passed'] is None
    assert call['analysis']['passed'] is None


def test_hosted_grade_aligns_message_timing_to_default_mark(tmp_path, monkeypatch, twilio_sdk):
    import io

    import soundfile as sf

    from telephony_voice_simulator.domains.amd.machine import SAMPLE_RATE, synth_tone

    monkeypatch.setattr(grade_hosted, 'PSTN_RESULTS_DIR', tmp_path / 'results')
    monkeypatch.setattr(grade_hosted, 'ASSETS_DIR', tmp_path)
    monkeypatch.setattr(grade_hosted, '_load_scenario', lambda _name: {
        'name': 'beep', 'machine': {'main': [{'tone': {'duration': 1}}, {'hold': 5}]},
        'expect': {'message_start_after': {'max': 3}},
    })
    import numpy as np

    wav = io.BytesIO()
    # The message starts after the record window opens; speech at sample 0 would be indeterminate.
    silence = np.zeros(int(0.3 * SAMPLE_RATE), dtype=np.int16)
    sf.write(wav, np.concatenate([silence, synth_tone(300, 1)]), SAMPLE_RATE, format='WAV')

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == 'sync.twilio.com':
            return httpx.Response(200, json={'data': {'scenario': 'beep', 'digits': []}})
        assert request.url.params['CallSid'] == 'CA1'
        return httpx.Response(200, json={'recordings': [{
            'sid': 'RE1', 'source': 'RecordVerb', 'date_created': 'Tue, 01 Dec 2026 10:00:00 +0000',
            'uri': '/2010-04-01/Accounts/AC1/Recordings/RE1.json',
        }]})

    def audio(_client, uri):
        assert uri == '/2010-04-01/Accounts/AC1/Recordings/RE1.json'
        return httpx.Response(200, content=wav.getvalue())

    monkeypatch.setattr(grade_hosted, '_recording_audio', audio)

    call = grade_hosted.grade_call_detail(twilio_sdk(handler), 'AC1', 'CA1')
    check = next(c for c in call['analysis']['checks'] if c['check'] == 'message_start_after')
    assert check['passed'] is True


def test_smoke_caller_defaults_to_another_voice_line(twilio_sdk):
    lines = [
        {'phone_number': '+15555550100', 'capabilities': {'voice': True}},
        {'phone_number': '+15555550101', 'capabilities': {'voice': False}},
        {'phone_number': '+15555550102', 'capabilities': {'voice': True}},
    ]
    client = twilio_sdk(lambda _r: httpx.Response(200, json={'incoming_phone_numbers': lines}))
    assert grade_hosted._other_line(client, 'AC1', '+15555550100') == '+15555550102'
    only = twilio_sdk(lambda _r: httpx.Response(200, json={'incoming_phone_numbers': lines[:2]}))
    with pytest.raises(ValueError, match='no other voice line'):
        grade_hosted._other_line(only, 'AC1', '+15555550100')
