"""Fake Claude API client for tests: returns scripted tool calls, counts usage."""

from types import SimpleNamespace


class FakeMessages:
    def __init__(self, handler):
        self.handler = handler
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        tool = kwargs["tool_choice"].get("name") or kwargs["tools"][0]["name"]
        result = self.handler(tool, kwargs)
        if isinstance(result, Exception):
            raise result
        return SimpleNamespace(
            content=[SimpleNamespace(type="tool_use", name=tool, input=result)],
            usage=SimpleNamespace(input_tokens=2000, output_tokens=300,
                                  cache_read_input_tokens=1500, cache_creation_input_tokens=0),
        )


class FakeClient:
    def __init__(self, handler):
        self.messages = FakeMessages(handler)


class AuthenticationError(Exception):
    """Same class name as anthropic.AuthenticationError."""

    status_code = 401
