"""The scorer returns a one-sentence summary, strengths and gaps written to Alex."""

from jobassist.filters import FilterResult
from jobassist.llm import Budget, Claude
from jobassist.models import CoOpCheck, Posting
from jobassist.scoring import SCORE_SCHEMA, SCORE_SYSTEM, ClaudeScorer
from jobassist.web.app import explain
from tests.fakes import FakeClient


def _scorer(profile, reply):
    client = FakeClient(lambda tool, kw: reply)
    claude = Claude("k", Budget(run_cap=1, month_spent=0, month_cap=15), client=client)
    return ClaudeScorer(claude, profile, "claude-haiku-5-5"), client


def test_schema_and_prompt_ask_for_second_person_parts():
    assert {"summary", "strengths", "gaps"} <= set(SCORE_SCHEMA["required"])
    assert '"you"' in SCORE_SYSTEM and "never \"he\"" in SCORE_SYSTEM


def test_scorer_returns_summary_strengths_gaps(profile):
    reply = {"score": 4, "summary": "Remote applied-AI internship that fits your projects.",
             "strengths": ["TypeScript and Python projects", "Remote, $22-30/hr", "", "x", "y"],
             "gaps": ["No LLM API experience listed yet", "Confirm the start date", "a", "b"],
             "co_op": "check", "co_op_reason": "Confirm it starts after your term ends."}
    scorer, _ = _scorer(profile, reply)
    p = Posting(source="greenhouse", company="Acme", title="Applied AI Intern",
                url="https://x.y/1", description="Build AI tools.")
    f = FilterResult(keep=True, reasons=[], job_type="internship", role_family="ai",
                     location_class="remote")
    r = scorer.score(p, f, CoOpCheck(status="check", reason="dates"))
    assert r.reason == "Remote applied-AI internship that fits your projects."
    assert len(r.strengths) == 4 and "" not in r.strengths
    assert len(r.gaps) == 3


def test_explain_splits_old_reasons():
    old = {"reason": "Fits the AI target well. Missing: LLM platform experience; "
                     "Prompt engineering experience", "strengths": None, "gaps": None}
    summary, strengths, gaps = explain(old)
    assert summary == "Fits the AI target well."
    assert strengths == [] and gaps == ["LLM platform experience",
                                        "Prompt engineering experience"]
    new = {"reason": "Good fit.", "strengths": '["a", "b"]', "gaps": '["c"]'}
    assert explain(new) == ("Good fit.", ["a", "b"], ["c"])
    assert explain(None) == (None, [], [])


def test_discord_embed_shows_fits_and_gaps():
    from jobassist.notify import Match, _embed

    m = Match(company="A", title="T", url="https://x", location="Remote", score=4,
              reason="Summary.", co_op="check", co_op_reason="dates", needs_housing=False,
              strengths=["s1", "s2", "s3"], gaps=["g1"])
    desc = _embed(m)["description"]
    assert "**Fits:** s1; s2" in desc and "s3" not in desc and "**Gaps:** g1" in desc
