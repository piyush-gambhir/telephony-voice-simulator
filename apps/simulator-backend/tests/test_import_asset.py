from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest

from telephony_voice_simulator.corpus import build, import_asset


@pytest.mark.parametrize("existing", [False, True])
def test_import_asset_updates_manifest_and_audio(tmp_path: Path, monkeypatch, existing: bool) -> None:
    assets = tmp_path / "assets"
    assets.mkdir()
    manifest = tmp_path / "metadata" / "custom.json"
    if existing:
        manifest.parent.mkdir()
        manifest.write_text('{"previous.wav": {"source_type": "official_public"}}')
    source = tmp_path / "source.wav"
    fake_audio = b"fake-wav" * 10
    source.write_bytes(fake_audio)

    monkeypatch.setattr(import_asset, "ASSETS_DIR", assets)
    monkeypatch.setattr(build, "MANIFEST", manifest)
    monkeypatch.setattr(
        import_asset,
        "CORPUS",
        {"ios26_name_reason_screen.wav": ("female", "Please state your name and reason.")},
    )
    monkeypatch.setattr(import_asset, "_to_48k_mono", lambda src, dst: shutil.copyfile(src, dst))
    out = import_asset.import_audio_asset(
        asset="ios26_name_reason_screen.wav",
        source=str(source),
        source_type="internal_device_capture",
        license_note="Recorded from test device with consent",
        transcript="The person you're calling is screening their calls.",
        commit_allowed=True,
    )

    assert out == assets / "ios26_name_reason_screen.wav"
    assert (assets / "ios26_name_reason_screen.wav").read_bytes() == fake_audio

    assert not (tmp_path / "assets_manifest.json").exists()
    saved = json.loads(manifest.read_text())
    if existing:
        assert saved["previous.wav"] == {"source_type": "official_public"}
    row = saved["ios26_name_reason_screen.wav"]
    assert row["source_type"] == "internal_device_capture"
    assert row["source_url"] == str(source)
    assert row["license_note"] == "Recorded from test device with consent"
    assert row["transcript_source"] == "manifest"
    assert row["transcript"] == "The person you're calling is screening their calls."
    assert row["voice_hint"] == "female"
    assert row["sha256"] == hashlib.sha256(fake_audio).hexdigest()
    assert row["commit_allowed"] is True
