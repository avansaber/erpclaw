import json
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from chatside import mock_model


def _post(base_url, body):
    req = urllib.request.Request(
        f"{base_url}/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req) as resp:
        ctype = resp.headers.get_content_type()
        payload = resp.read().decode("utf-8")
    return ctype, payload


def _events(payload):
    return [e for e in payload.split("\n\n") if e.strip()]


def test_mock_tool_call_then_text():
    script = [
        {"call": {"name": "books_get_metric", "arguments": {"metric": "receivables"}}},
        {"text": "You are owed 585.00 USD."},
    ]
    server, base = mock_model.start(script)
    try:
        body1 = {"model": "mock-small", "messages": [{"role": "user", "content": "hi"}], "stream": True}
        ctype, payload = _post(base, body1)
        assert ctype == "text/event-stream"
        events = _events(payload)
        assert len(events) == 4
        assert events[3].strip() == "data: [DONE]"
        first = json.loads(events[0].split("data:", 1)[1].strip())
        assert first["id"] == "mock-1"
        assert first["object"] == "chat.completion.chunk"
        assert first["created"] == 0
        assert first["model"] == "mock-small"
        delta = first["choices"][0]["delta"]
        assert first["choices"][0]["finish_reason"] is None
        assert delta["tool_calls"][0]["id"] == "call_1"
        assert delta["tool_calls"][0]["type"] == "function"
        assert delta["tool_calls"][0]["function"]["name"] == "books_get_metric"
        assert json.loads(delta["tool_calls"][0]["function"]["arguments"]) == {
            "metric": "receivables"
        }
        second = json.loads(events[1].split("data:", 1)[1].strip())
        assert second["choices"][0]["finish_reason"] == "tool_calls"
        third = json.loads(events[2].split("data:", 1)[1].strip())
        assert third["choices"] == []
        assert third["usage"] == {"prompt_tokens": 0, "completion_tokens": 0, "total_tokens": 0}

        body2 = {"model": "mock-small", "messages": [{"role": "user", "content": "again"}], "stream": True}
        _, payload2 = _post(base, body2)
        events2 = _events(payload2)
        assert len(events2) == 4
        assert events2[3].strip() == "data: [DONE]"
        t_first = json.loads(events2[0].split("data:", 1)[1].strip())
        assert t_first["choices"][0]["delta"]["content"] == "You are owed 585.00 USD."
        assert t_first["choices"][0]["finish_reason"] is None
        t_second = json.loads(events2[1].split("data:", 1)[1].strip())
        assert t_second["choices"][0]["finish_reason"] == "stop"
        t_third = json.loads(events2[2].split("data:", 1)[1].strip())
        assert "usage" in t_third

        assert server.requests == [body1, body2]
    finally:
        server.shutdown()
        server.server_close()


def test_mock_records_to_file_and_answers_done(tmp_path):
    record = tmp_path / "requests.jsonl"
    server, base = mock_model.start([{"text": "hello"}], record_path=str(record))
    try:
        body = {"model": "mock-small", "messages": [], "stream": True}
        _, payload = _post(base, body)
        assert "hello" in payload
        _, payload2 = _post(base, body)
        assert "done" in payload2
        lines = record.read_text(encoding="utf-8").strip().splitlines()
        assert len(lines) == 2
        assert json.loads(lines[0]) == body
        assert server.requests == [body, body]
    finally:
        server.shutdown()
        server.server_close()


def test_mock_call_ids_increase():
    script = [
        {"call": {"name": "a", "arguments": {}}},
        {"call": {"name": "b", "arguments": {}}},
    ]
    server, base = mock_model.start(script)
    try:
        body = {"model": "mock-small", "messages": [], "stream": True}
        _, p1 = _post(base, body)
        _, p2 = _post(base, body)
        id1 = json.loads(_events(p1)[0].split("data:", 1)[1])["choices"][0]["delta"][
            "tool_calls"
        ][0]["id"]
        id2 = json.loads(_events(p2)[0].split("data:", 1)[1])["choices"][0]["delta"][
            "tool_calls"
        ][0]["id"]
        assert (id1, id2) == ("call_1", "call_2")
    finally:
        server.shutdown()
        server.server_close()
