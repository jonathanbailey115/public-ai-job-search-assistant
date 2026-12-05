from conftest import TODAY
from fakes import FakeClient

from jobassist.coverletter import (
    ClaudeCoverWriter,
    CoverLetter,
    CoverParagraph,
    asks_for_cover_letter,
    check_letter,
    check_paragraph,
    heuristic_letter,
    render_letter,
)
from jobassist.filters import apply_filters
from jobassist.llm import Budget, Claude
from jobassist.models import Posting

POST = Posting(source="greenhouse", company="Riverbend Health", title="IT Support Intern",
               location="Springfield, ST", url="https://example.com/1",
               description="Summer 2027 IT help desk internship, 12 weeks. You will support "
                           "staff with Windows laptops and learn Microsoft Intune. Please "
                           "include a cover letter.")


def test_asks_for_cover_letter():
    assert asks_for_cover_letter("Please attach a resume and cover letter.")
    assert asks_for_cover_letter("Cover letter (optional)")
    assert not asks_for_cover_letter("No cover letter needed, just your resume.")
    assert not asks_for_cover_letter("Cover letters are not required.")
    assert not asks_for_cover_letter("Send your resume.")


def test_verbatim_paragraph_passes(profile):
    facts = [profile.facts["exp.grocer.b1"], profile.facts["exp.grocer.b4"]]
    text = " ".join(f.text for f in facts)
    assert check_paragraph(text, [f.id for f in facts], profile, POST.description) == []


def test_reworded_paragraph_passes(profile):
    text = ("At FreshMart I pick items for customers' online grocery orders and help shoppers "
            "find what they need, which taught me to stay patient and clear with people.")
    problems = check_paragraph(text, ["exp.grocer.b1", "exp.grocer.b4"], profile,
                               POST.description)
    assert problems == [], problems


def test_learning_a_posting_tool_is_allowed_but_claiming_it_is_not(profile):
    ok = ("I configured my own Linux server and would be glad to learn Intune as part of "
          "this internship.")
    assert not any("intune" in p.lower() for p in check_paragraph(
        ok, ["proj.homelab.b1"], profile, POST.description))
    bad = "I have used Kubernetes to deploy services on my Linux server."
    problems = check_paragraph(bad, ["proj.homelab.b1"], profile, POST.description)
    assert any("kubernetes" in p for p in problems)


def test_invented_claims_rejected(profile):
    cases = [
        ("I led a team of 12 associates at FreshMart.", ["exp.grocer.b1"], "led"),
        ("I processed 500 orders a day at FreshMart.", ["exp.grocer.b1"], "500"),
        ("At Springfield Hardware I picked grocery orders.", ["exp.grocer.b1"],
         "Springfield Hardware"),
        ("Something true.", [], "cites no facts"),
        ("Something true.", ["exp.nope.b9"], "unknown fact"),
    ]
    for text, sources, expect in cases:
        problems = check_paragraph(text, sources, profile, POST.description)
        assert any(expect.lower() in p.lower() for p in problems), (text, problems)


def test_posting_numbers_are_allowed(profile):
    text = ("A 12 week help desk internship fits what I have practiced at FreshMart: helping "
            "shoppers with directions and questions.")
    assert check_paragraph(text, ["exp.grocer.b4"], profile, POST.description) == []


def test_check_letter_drops_bad_paragraphs_and_falls_back(profile):
    f = apply_filters(POST, today=TODAY)
    good = CoverParagraph(profile.facts["exp.grocer.b1"].text, ["exp.grocer.b1"])
    bad = CoverParagraph("I managed the whole pickup department.", ["exp.grocer.b1"])
    letter = CoverLetter("Dear Hiring Team,", "I am applying for the IT Support Intern role.",
                         [good, bad], "Thanks.", "Sincerely,\nAlex Example",
                         model="claude-sonnet-5-5")
    out = check_letter(letter, POST, f, profile, "likely")
    assert out.model == "heuristic"  # only 1 of 2 paragraphs survived
    assert any("paragraph 2 removed" in n for n in out.notes)

    claims = CoverLetter("Dear Hiring Team,", "I have built huge systems for you.",
                         [good, CoverParagraph(profile.facts["exp.grocer.b2"].text,
                                               ["exp.grocer.b2"])],
                         "Thanks.", "Sincerely,", model="claude-sonnet-5-5")
    out = check_letter(claims, POST, f, profile, "likely")
    assert out.model == "claude-sonnet-5-5" and len(out.body) == 2
    assert out.opening.startswith("I am applying for the IT Support Intern position")
    assert any("opening replaced" in n for n in out.notes)


def test_heuristic_letter_is_all_verbatim_and_has_closing(profile):
    f = apply_filters(POST, today=TODAY)
    letter = heuristic_letter(POST, f, profile, "likely")
    assert letter.text.startswith("Dear Hiring Team,")
    assert "June 1, 2027" in letter.closing
    assert "academic credit at Example State University" in letter.closing
    for para in letter.body:
        for sid in para.sources:
            assert profile.facts[sid].text in para.text
    # the co-op line is only for internships the co-op check didn't rule out
    assert "co-op" not in heuristic_letter(POST, f, profile, "no").closing


def test_claude_cover_writer_checked(profile, tmp_path):
    def handler(tool, kwargs):
        assert tool == "write_cover_letter"
        return {"opening": "The IT Support Intern role at Riverbend Health matches what I "
                           "enjoy most: helping people with technology.",
                "paragraphs": [
                    {"text": profile.facts["proj.homelab.b1"].text,
                     "sources": ["proj.homelab.b1"]},
                    {"text": "At FreshMart I assist in-store shoppers with directions and "
                             "questions.", "sources": ["exp.grocer.b4"]},
                    {"text": "I am a certified Cisco expert.", "sources": ["edu.esu.net420"]},
                ]}

    budget = Budget(run_cap=1.0)
    writer = ClaudeCoverWriter(Claude("k", budget, client=FakeClient(handler)), profile,
                               "claude-sonnet-5-5")
    f = apply_filters(POST, today=TODAY)
    out = check_letter(writer.write(POST, f, "likely"), POST, f, profile, "likely")
    assert len(out.body) == 2 and any("paragraph 3 removed" in n for n in out.notes)
    assert budget.spent > 0
    pdf = render_letter(out.text, profile, tmp_path / "cl.pdf")
    assert pdf.read_bytes().startswith(b"%PDF")
