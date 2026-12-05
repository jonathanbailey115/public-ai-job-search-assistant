"""ATS keyword check: extraction, the three groups, title and numbers checks, storage."""

from jobassist.factcheck import apply_factcheck
from jobassist.filters import FilterResult
from jobassist.keywords import (
    KeywordExtractor,
    classify,
    clean_keywords,
    extract_keywords,
    heuristic_keywords,
    keyword_report,
    keywords_for_prompt,
)
from jobassist.models import Posting
from jobassist.tailor import heuristic_tailor


def _f(family):
    return FilterResult(keep=True, reasons=[], job_type="internship", role_family=family,
                        location_class="remote")


IT = Posting(source="greenhouse", company="Globex", title="IT Services Intern",
             url="https://x.y/it",
             description="Provide help desk support. Troubleshooting Windows PCs, Active "
                         "Directory, ticketing in ServiceNow. Linux and networking a plus. "
                         "Version control with Git. Customer service skills required.")
AI = Posting(source="greenhouse", company="Acme Corp", title="Applied AI Intern",
             url="https://x.y/ai",
             description="Build tools with large language models and Python. React front-end "
                         "experience, Docker, Kubernetes. Prompt engineering.")


def test_heuristic_finds_posting_terms_in_order():
    terms = [k["term"].lower() for k in heuristic_keywords(IT)]
    for t in ("help desk", "troubleshooting", "active directory", "servicenow", "linux",
              "git", "customer service"):
        assert t in terms
    assert terms.index("help desk") < terms.index("linux")


def test_ai_keywords_must_occur_in_the_posting():
    kws = clean_keywords([{"term": "Python", "kind": "skill", "required": True},
                          {"term": "Rust", "kind": "skill"},  # not in the posting: dropped
                          {"term": "python", "kind": "skill"},  # duplicate
                          {"term": "Docker", "kind": "tool"}], AI)
    assert [k["term"] for k in kws] == ["Python", "Docker"]
    assert kws[0]["required"] is True


class _FakeClaude:
    def __init__(self, items=None, error=None):
        self.items, self.error, self.calls = items, error, 0

    def call_tool(self, **kw):
        self.calls += 1
        assert kw["tool_name"] == "list_keywords" and kw["purpose"] == "keywords"
        if self.error:
            raise self.error
        return {"keywords": self.items}, 0.0


def test_extract_uses_ai_and_falls_back_to_the_scan():
    kws, method = extract_keywords(AI, KeywordExtractor(
        _FakeClaude([{"term": "React", "kind": "skill"}]), "claude-haiku-5-5"))
    assert method == "ai" and [k["term"] for k in kws] == ["React"]
    kws, method = extract_keywords(AI, KeywordExtractor(
        _FakeClaude(error=ValueError("bad reply")), "claude-haiku-5-5"))
    assert method == "heuristic" and kws


def test_three_groups(profile):
    r = apply_factcheck(heuristic_tailor(IT, _f("it-support"), profile), profile)
    kws = [{"term": t, "kind": "skill"} for t in
           ("Linux", "Git", "Active Directory", "ServiceNow", "relational databases")]
    rep = classify(kws, r, profile)
    have = {k["term"] for k in rep["have"]}
    say = {k["term"]: k for k in rep["say_differently"]}
    missing = {k["term"] for k in rep["missing"]}
    assert {"Linux", "Git"} <= have
    assert missing == {"Active Directory", "ServiceNow"}
    assert say["relational databases"]["evidence"] == "skill.dbdesign"
    assert "only where that fact supports it" in say["relational databases"]["suggestion"]
    assert rep["coverage"] == round(100 * len(have) / len(kws))


def test_react_on_ai_resume_counts_as_have(profile):
    r = apply_factcheck(heuristic_tailor(AI, _f("ai"), profile), profile)
    rep = classify([{"term": "React", "kind": "skill"}, {"term": "Kubernetes", "kind": "tool"}],
                   r, profile)
    assert [k["term"] for k in rep["have"]] == ["React"]
    assert [k["term"] for k in rep["missing"]] == ["Kubernetes"]


def test_missing_keywords_never_reach_the_resume(profile):
    r = apply_factcheck(heuristic_tailor(IT, _f("it-support"), profile), profile)
    text = " ".join(b.text for g in (r.projects, r.experience, r.support) for e in g
                    for b in e.bullets)
    assert "Active Directory" not in text and "ServiceNow" not in text


def test_report_title_and_numbers(profile):
    r = apply_factcheck(heuristic_tailor(IT, _f("it-support"), profile), profile)
    rep = keyword_report(IT, r, profile, heuristic_keywords(IT), "heuristic")
    assert rep["title"]["title"] == "IT Services Intern" and rep["title"]["on_resume"]
    assert 0 <= rep["numbers"]["with_numbers"] <= rep["numbers"]["total"]
    ai = apply_factcheck(heuristic_tailor(AI, _f("ai"), profile), profile)
    rep = keyword_report(AI, ai, profile, heuristic_keywords(AI), "heuristic")
    assert rep["title"]["on_resume"] is False and "No objective" in rep["title"]["note"]


def test_prompt_lists_have_and_never_add(profile):
    text = keywords_for_prompt([{"term": "React", "kind": "skill"},
                                {"term": "Kubernetes", "kind": "tool"}], profile)
    assert "React (skill.react)" in text
    assert "Never add" in text and "Kubernetes" in text.split("Never add")[1]


def test_heuristic_tailor_puts_posting_named_skills_first(profile):
    r = heuristic_tailor(AI, _f("ai"), profile)
    assert r.skill_ids.index("skill.react") < 5
    assert r.skill_ids.index("skill.python") < 5


def test_report_is_stored_and_served(profile, tmp_path):
    from jobassist.db import Store

    store = Store(tmp_path / "db.sqlite")
    store.add_posting_if_new(IT)
    r = apply_factcheck(heuristic_tailor(IT, _f("it-support"), profile), profile)
    store.add_application(IT.key, "prepared", None, None, [])
    store.update_application(IT.key, keywords_json=keyword_report(
        IT, r, profile, heuristic_keywords(IT), "heuristic"))
    import json
    saved = json.loads(store.get_application(IT.key)["keywords_json"])
    assert saved["method"] == "heuristic" and "missing" in saved
