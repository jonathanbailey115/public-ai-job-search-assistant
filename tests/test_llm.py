import pytest
from fakes import AuthenticationError, FakeClient

from jobassist.llm import AuthFailed, Budget, BudgetExceeded, Claude, estimate_cost


def test_costs():
    assert estimate_cost("claude-haiku-5-5", 1_000_000, 0) == pytest.approx(0.10)
    assert estimate_cost("claude-haiku-5-5", 0, 1_000_000) == pytest.approx(0.50)
    assert estimate_cost("claude-sonnet-5-5", 1_000_000, 1_000_000) == pytest.approx(12.0)
    # cache reads are cheap, cache writes cost 1.25x
    assert estimate_cost("claude-sonnet-5-5", 0, 0, cache_read=1_000_000) == pytest.approx(0.10)
    assert estimate_cost("claude-haiku-5-5", 0, 0, cache_write=1_000_000) == pytest.approx(0.125)
    assert estimate_cost("some-new-model", 1_000_000, 0) == pytest.approx(2.0)


def test_budget_caps():
    b = Budget(run_cap=0.01)
    b.spent = 0.0095
    with pytest.raises(BudgetExceeded):
        b.check(reserve=0.002)
    m = Budget(run_cap=5.0, month_spent=14.99, month_cap=15.0)
    with pytest.raises(BudgetExceeded):
        m.check(reserve=0.02)


def test_call_tool_uses_cache_and_records_usage():
    seen = []
    budget = Budget(run_cap=1.0, on_usage=lambda **u: seen.append(u))
    client = FakeClient(lambda tool, kw: {"score": 4})
    data, cost = Claude("k", budget, client=client).call_tool(
        model="claude-haiku-5-5", purpose="score", system_static="PROFILE", system_dynamic="",
        user="posting", tool_name="record_score", tool_description="d",
        schema={"type": "object"})
    assert data == {"score": 4} and cost > 0 and seen and seen[0]["purpose"] == "score"
    sent = client.messages.calls[0]
    assert sent["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert sent["tool_choice"] == {"type": "tool", "name": "record_score"}


def test_auth_errors_become_auth_failed():
    client = FakeClient(lambda tool, kw: AuthenticationError("invalid x-api-key"))
    with pytest.raises(AuthFailed):
        Claude("bad", Budget(run_cap=1.0), client=client).call_tool(
            model="claude-haiku-5-5", purpose="score", system_static="s", system_dynamic="",
            user="u", tool_name="t", tool_description="d", schema={"type": "object"})


def test_model_rejecting_forced_tool_choice_falls_back_to_auto():
    from types import SimpleNamespace

    from jobassist.llm import Budget, Claude

    class BadRequestError(Exception):
        status_code = 400

    usage = SimpleNamespace(input_tokens=1000, output_tokens=200, cache_read_input_tokens=0,
                            cache_creation_input_tokens=0)
    calls = []
    replies = iter(["text-only", "tool"])

    class Messages:
        def create(self, **kw):
            calls.append(kw)
            if kw["tool_choice"]["type"] == "tool":
                raise BadRequestError('400 tool_choice: type "tool" and "any" are not '
                                      "supported for this model.")
            if next(replies) == "text-only":
                return SimpleNamespace(content=[SimpleNamespace(type="text", text="Sure!")],
                                       usage=usage)
            return SimpleNamespace(content=[SimpleNamespace(type="tool_use", name="record",
                                                            input={"ok": 1})], usage=usage)

    Claude._no_forced_tool.discard("model-x")
    c = Claude("k", Budget(run_cap=1, month_spent=0, month_cap=15),
               client=SimpleNamespace(messages=Messages()))
    data, cost = c.call_tool(model="model-x", purpose="tailor", system_static="s",
                             system_dynamic="", user="u", tool_name="record",
                             tool_description="d", schema={"type": "object"})
    assert data == {"ok": 1} and cost > 0
    assert [k["tool_choice"]["type"] for k in calls] == ["tool", "auto", "auto"]
    assert "record tool" in calls[1]["messages"][0]["content"]
    # the model is remembered: the next call goes straight to auto
    calls.clear()
    replies = iter(["tool"])
    c.call_tool(model="model-x", purpose="tailor", system_static="s", system_dynamic="",
                user="u", tool_name="record", tool_description="d", schema={"type": "object"})
    assert [k["tool_choice"]["type"] for k in calls] == ["auto"]
    Claude._no_forced_tool.discard("model-x")
