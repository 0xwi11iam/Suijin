"""The compaction block reaches the transcript: a journaled compaction record is
shaped as a `compaction` event carrying its real duration, and the conversation
continues as if nothing happened (operator 2026-12-15)."""

from suijin.server.web import console_api


def test_a_compaction_record_is_shaped_with_its_duration():
    records = [
        {"kind": "assistant.message", "phase": "compaction", "agent": "agent-0001-host",
         "elapsed_ms": 14_200,
         "content": "context compacted (ai, budget): 128k → 16k chars, 40 msgs summarized, 5 kept, 2 pins",
         "ts": "2026-12-15T10:00:00Z"},
        {"kind": "assistant.message", "phase": "say", "agent": "agent-0001-host",
         "content": "Continuing the recon.", "seq": 3, "ts": "2026-12-15T10:00:01Z"},
    ]
    shaped = console_api._shape_events("s1", records)
    compaction = [event for event in shaped if event.get("type") == "compaction"]
    assert len(compaction) == 1
    assert compaction[0]["state"] == "done"
    assert compaction[0]["elapsedMs"] == 14_200
    # The conversation continues: the say still lands as its own event.
    assert any(event.get("type") == "say" for event in shaped)


def test_a_compaction_record_without_a_duration_reads_as_running():
    shaped = console_api._shape_events("s1", [
        {"kind": "assistant.message", "phase": "compaction", "agent": "a", "content": "context compacted"},
    ])
    compaction = [event for event in shaped if event.get("type") == "compaction"]
    assert compaction and compaction[0]["state"] == "running"
    assert "elapsedMs" not in compaction[0]
