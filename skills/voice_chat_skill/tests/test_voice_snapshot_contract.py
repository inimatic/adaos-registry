from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import sys
from types import SimpleNamespace


def load_handler(monkeypatch, name):
    source = Path(__file__).resolve().parents[1] / "handlers" / "main.py"
    spec = spec_from_file_location(name, source)
    assert spec is not None and spec.loader is not None
    handler = module_from_spec(spec)
    monkeypatch.setitem(sys.modules, name, handler)
    spec.loader.exec_module(handler)
    return handler


def bind_outputs(monkeypatch, handler, memory, projections, streams):
    def project(slot, payload, *, webspace_id):
        projections.append((slot, deepcopy(payload), webspace_id))

    def publish(receiver, payload, *, webspace_id, force, meta):
        streams.append((receiver, deepcopy(payload), webspace_id, force, meta))

    def remember(key, value):
        memory[key] = deepcopy(value)

    monkeypatch.setattr(handler, "memory_get", memory.get)
    monkeypatch.setattr(handler, "memory_set", remember)
    monkeypatch.setattr(handler, "ctx_subnet", SimpleNamespace(set=project))
    monkeypatch.setattr(handler, "_STREAM_RUNTIME", SimpleNamespace(publish_snapshot=publish))


def test_snapshot_recovers_bounded_voice_tail_after_a_process_restart(monkeypatch):
    memory = {}
    projections = []
    streams = []
    handler = load_handler(monkeypatch, "voice_snapshot_first_process")
    bind_outputs(monkeypatch, handler, memory, projections, streams)
    context = {"conversation_id": "conv.voice-fixture", "thread_id": "topic-a"}

    def ledger(conversation_id, *, thread_id, limit):
        assert (conversation_id, thread_id, limit) == ("conv.voice-fixture", "topic-a", 8)
        return {
            "messages": [
                {"id": f"m{index}", "from": "user", "text": f"sample {index}", "ts": index}
                for index in range(12)
            ],
            "total_message_count": 12,
            "has_more_before": True,
            "before_cursor": "older",
        }

    monkeypatch.setattr(handler.sdk_conversation, "get", ledger)
    receipt = handler.get_snapshot(
        _payload={"_meta": context}, webspace_id="voice-fixture-a", target_node_id="audio-a"
    )
    assert receipt["status"] == "snapshot_published"
    assert receipt["history_mode"] == "conversation_ledger"
    assert receipt["total_message_count"] == 12
    assert receipt["retained_message_count"] == 8
    receiver, payload, webspace, force, meta = streams[-1]
    assert (receiver, webspace, force, meta) == (
        "voice_chat.messages", "voice-fixture-a", True, {"target_node_id": "audio-a"}
    )
    assert [row["id"] for row in payload["messages"]] == [f"m{index}" for index in range(4, 12)]
    assert payload["has_more_before"] and payload["before_cursor"] == "older"
    slot, projection, webspace = projections[-1]
    assert (slot, webspace, projection["status"]) == ("voice_chat.state", "voice-fixture-a", "ready")
    assert "messages" not in projection
    assert projection["last_message"]["id"] == "m11"

    restarted = load_handler(monkeypatch, "voice_snapshot_after_restart")
    bind_outputs(monkeypatch, restarted, memory, projections, streams)

    def unavailable(*_args, **_kwargs):
        raise ConnectionError("controlled ledger outage")

    monkeypatch.setattr(restarted.sdk_conversation, "get", unavailable)
    recovered = restarted.get_snapshot(
        _payload={"_meta": context}, webspace_id="voice-fixture-a", target_node_id="audio-a"
    )
    assert recovered["history_mode"] == "skill_memory_fallback"
    assert recovered["retained_message_count"] == 8
    assert [row["id"] for row in streams[-1][1]["messages"]] == [f"m{index}" for index in range(4, 12)]

    unrelated = restarted.get_snapshot(webspace_id="voice-fixture-b", target_node_id="audio-b")
    assert unrelated["retained_message_count"] == 0
    assert streams[-1][1]["messages"] == []
    assert projections[-1][1]["status"] == "empty"
