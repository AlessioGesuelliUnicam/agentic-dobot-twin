"""Backend.chat (building/build_agent.py): what happens when the model server answers HTTP 500.

29 Nov: qwen3.8:27b sometimes writes a tool call that Ollama cannot parse ("qwen3.5 tool call parsing failed: XML
syntax error") and Ollama answers 500. Before, the run stopped; now the turn is asked again, at most MAX_RETRY
times, with a note that changes the request (at temperature 0 the same request would give the same broken answer).
"""
from types import SimpleNamespace

import pytest

import build_agent as F1


class FakeHTTPResponse:
    def __init__(self, status, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text

    def json(self):
        return self._data

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


class FakeHTTP:
    """Answers the posts in order and keeps the bodies that were sent."""

    def __init__(self, answers):
        self.answers, self.bodies = list(answers), []

    def post(self, url, json):
        self.bodies.append(json)
        return self.answers.pop(0)


OK_OLLAMA = FakeHTTPResponse(200, {"message": {"role": "assistant", "content": "done",
                                               "tool_calls": [{"function": {"name": "get_latest", "arguments": {}}}]}})
OK_OPENAI = FakeHTTPResponse(200, {"choices": [{"message": {"role": "assistant", "content": "done"}}]})
E500 = FakeHTTPResponse(500, text='{"error":"tool call parsing failed"}')


def backend(kind, answers):
    a = SimpleNamespace(backend=kind, model="m", base_url="http://x", num_ctx=1024, max_answer_tokens=100,
                        think="default")
    b = F1.Backend(a)
    b.http = FakeHTTP(answers)
    return b


MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "question"}]


def test_a_500_is_asked_again_with_the_note():
    b = backend("ollama", [E500, OK_OLLAMA])
    msg, calls = b.chat(list(MESSAGES), [])
    assert msg["content"] == "done" and calls[0][1] == "get_latest"
    assert b.retries == 1
    first, second = b.http.bodies
    assert first["messages"] == MESSAGES                       # the first request is the normal one
    assert second["messages"][:-1] == MESSAGES                 # the second adds only the note at the end
    assert second["messages"][-1] == {"role": "user", "content": F1.RETRY_NOTE}


def test_the_note_is_not_kept_in_the_history():
    b = backend("ollama", [E500, OK_OLLAMA])
    history = list(MESSAGES)
    b.chat(history, [])
    assert history == MESSAGES


def test_after_max_retry_the_error_reaches_the_caller():
    b = backend("ollama", [E500] * (F1.MAX_RETRY + 1))
    with pytest.raises(F1.ServerError500):
        b.chat(list(MESSAGES), [])
    assert b.retries == F1.MAX_RETRY
    assert len(b.http.bodies) == F1.MAX_RETRY + 1


def test_other_errors_are_not_retried():
    b = backend("ollama", [FakeHTTPResponse(404, text="model not found")])
    with pytest.raises(RuntimeError):
        b.chat(list(MESSAGES), [])
    assert b.retries == 0 and len(b.http.bodies) == 1


def test_no_retry_when_the_first_answer_is_good():
    b = backend("ollama", [OK_OLLAMA])
    b.chat(list(MESSAGES), [])
    assert b.retries == 0 and len(b.http.bodies) == 1


def test_the_openai_backend_is_retried_too():
    b = backend("openai", [E500, OK_OPENAI])
    msg, calls = b.chat(list(MESSAGES), [])
    assert msg["content"] == "done" and calls == []
    assert b.retries == 1


# 2 Dec: a model in the cloud (Gemini API): the key in the header, no seed, and a 429 waited and asked again
class FakeHTTPHeaders(FakeHTTP):
    def __init__(self, answers):
        super().__init__(answers)
        self.headers, self.urls = [], []

    def post(self, url, json, headers=None):
        self.urls.append(url)
        self.headers.append(headers)
        return super().post(url, json)


def test_the_cloud_backend_sends_the_key_and_waits_on_429(monkeypatch):
    monkeypatch.setattr(F1.time, "sleep", lambda s: None)
    a = SimpleNamespace(backend="openai", model="gemini-x", base_url="https://g/v1beta/openai", num_ctx=1024,
                        max_answer_tokens=100, think="default", chat_url="https://g/v1beta/openai/chat/completions",
                        api_key="KEY", no_seed=True)
    b = F1.Backend(a)
    b.http = FakeHTTPHeaders([FakeHTTPResponse(429, text="quota"), OK_OPENAI])
    msg, calls = b.chat(list(MESSAGES), [])
    assert msg["content"] == "done" and len(b.http.bodies) == 2
    assert b.http.urls[0] == "https://g/v1beta/openai/chat/completions"
    assert b.http.headers[0] == {"Authorization": "Bearer KEY"} and "seed" not in b.http.bodies[0]
