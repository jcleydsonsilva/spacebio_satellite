"""chat/1: language-model work on the local Ollama."""
import pytest
import requests

from spacebio_satellite import chat


def task(**payload):
    body = {"model": "gemma3:12b", "messages": [{"role": "user", "content": "Write a line."}], "format": {"type": "object"}, "options": {"temperature": 0}}
    body.update(payload)
    return {"id": 7, "kind": "chat/1", "payload": body}


class FakeResponse:
    def __init__(self, status=200, content='{"ok": true}'):
        self.status_code, self._content = status, content

    def json(self):
        return {"message": {"content": self._content}}


class FakeSession:
    def __init__(self, response=None, error=None):
        self.response, self.error, self.calls = response or FakeResponse(), error, []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        if self.error:
            raise self.error
        return self.response


def test_runs_the_payload_on_the_local_ollama():
    session = FakeSession()
    answer = chat.run(task(), session=session, clock=iter([0.0, 12.5]).__next__)
    assert answer == {"content": '{"ok": true}', "model": "gemma3:12b", "seconds": 12.5}
    url, body = session.calls[0]
    assert url == "http://127.0.0.1:11434/api/chat" and body["stream"] is False


def test_refuses_a_model_that_was_not_allowed_and_odd_payloads():
    with pytest.raises(chat.ChatRefused):
        chat.run(task(model="llama3:70b"), session=FakeSession())
    with pytest.raises(chat.ChatRefused):
        chat.run(task(tools=[{"name": "shell"}]), session=FakeSession())
    with pytest.raises(chat.ChatRefused):
        chat.run({"id": 1, "kind": "chat/1"}, session=FakeSession())


def test_only_talks_to_this_computer():
    with pytest.raises(chat.ChatRefused):
        chat.run(task(), ollama="http://example.org:11434", session=FakeSession())
    assert chat.local_url("http://localhost:11434/") == "http://localhost:11434"


def test_ollama_down_or_without_the_model():
    with pytest.raises(chat.ChatFailed, match="ollama serve"):
        chat.run(task(), session=FakeSession(error=requests.ConnectionError()))
    with pytest.raises(chat.ChatFailed, match="ollama pull"):
        chat.run(task(), session=FakeSession(FakeResponse(status=404)))
