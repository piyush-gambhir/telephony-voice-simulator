from contextlib import contextmanager

from telephony_voice_simulator.service.customer.sessions import list_sessions
from telephony_voice_simulator.storage.sqlite import SQLiteSimulatorStore


def measure_lists():
    reads = []

    class TracedStore(SQLiteSimulatorStore):
        @contextmanager
        def _connect(self):
            with super()._connect() as db:
                db.set_trace_callback(reads.append)
                yield db

    store = TracedStore(":memory:")
    try:
        for i in range(100):
            store.upsert_incoming_call(
                call_id=str(i), started_at=f"2026-01-01T00:{i // 60:02}:{i % 60:02}Z",
                analysis={"customer_dialogue": []} if i == 0 else {},
            )
        for call, recording in [("0", "first"), ("99", "other"), ("0", "last")]:
            store.upsert_recording(
                call_id=call, recording_id=recording, provider="twilio",
                kind="message", status="completed",
            )

        reads.clear()
        calls = store.list_incoming_calls()
        history = len(reads)
        assert [c.id for c in calls] == [str(i) for i in reversed(range(100))]
        assert [r.id for r in calls[0].recordings] == ["other"]
        assert not calls[1].recordings
        assert [r.id for r in calls[-1].recordings] == ["first", "last"]

        reads.clear()
        pending = store.list_calls_awaiting_finalization()
        recovery = len(reads)
        assert {c.id for c in pending} == {"0", "99"}

        reads.clear()
        assert [s["call_id"] for s in list_sessions(store)] == ["0"]
        return history, recovery, len(reads)
    finally:
        store.close()


def test_call_lists_batch_recordings_and_sessions_skip_them():
    assert measure_lists() == (2, 2, 1)
