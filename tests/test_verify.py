from datetime import UTC, datetime

from jobassist.models import Posting
from jobassist.verify import Net, registrable, same_title, verify

TODAY = datetime(2026, 12, 10, tzinfo=UTC)


def P(url, title="Software Engineering Intern", company="Acme Robotics", description="",
      source="jsearch"):
    return Posting(source=source, company=company, title=title, url=url,
                   location="Remote", description=description)


class FakeFetcher:
    def __init__(self, routes):
        self.routes, self.calls = routes, []

    def get_json(self, url, params=None, headers=None):
        self.calls.append(url)
        for part, data in self.routes.items():
            if part in url:
                return data
        return None


def test_company_hiring_system_is_real():
    v = verify(P("https://job-boards.greenhouse.io/acme/jobs/123"), today=TODAY)
    assert v.level == "real" and v.good and not v.reasons
    v = verify(P("https://jobs.ashbyhq.com/G2/95a9", company="G2", source="ashby"), today=TODAY)
    assert v.level == "real"


def test_job_board_or_unknown_site_needs_a_check():
    v = verify(P("https://www.indeed.com/viewjob?jk=1"), today=TODAY)
    assert v.level == "check" and any("job board" in r for r in v.reasons)
    v = verify(P("https://random-careers.example.org/job/1"), today=TODAY)
    assert v.level == "check"


def test_scam_signs_are_fake():
    for text in ("Interviews are held on Telegram with our hiring manager.",
                 "We will send you a check to purchase equipment from our vendor.",
                 "Please share your bank account number with your application."):
        v = verify(P("https://job-boards.greenhouse.io/acme/jobs/1", description=text),
                   today=TODAY)
        assert v.level == "fake", text
    v = verify(P("https://www.handpickedjobs.com/start/?job=app-testing"), today=TODAY)
    assert v.level == "fake"


def test_weaker_signs_keep_it_at_check():
    v = verify(P("https://job-boards.greenhouse.io/acme/jobs/1",
                 description="No experience required! Earn $45/hour. Email hr.acme@gmail.com"),
               today=TODAY)
    assert v.level == "check"
    assert any("personal email" in r for r in v.reasons)
    assert any("high pay" in r for r in v.reasons)


def test_found_on_company_board_confirms_a_job_board_listing():
    f = FakeFetcher({"boards-api.greenhouse.io/v1/boards/acmerobotics":
                     {"jobs": [{"title": "Software Engineering Intern (Summer 2027)",
                                "absolute_url": "https://job-boards.greenhouse.io/x/1"}]}})
    v = verify(P("https://www.linkedin.com/jobs/view/1"), Net(f), today=TODAY)
    assert v.level == "real" and any("company's own job board" in g for g in v.good)


def test_new_website_is_fake_and_lookups_are_cached():
    class Store:
        def __init__(self):
            self.s = {}

        def get_settings(self):
            return self.s

        def put_setting(self, k, v):
            self.s[k] = v

    store = Store()
    f = FakeFetcher({"rdap.org/domain/acmerobotics-hiring.com":
                     {"events": [{"eventAction": "registration",
                                  "eventDate": "2026-10-01T00:00:00Z"}]}})
    p = P("https://careers.acmerobotics-hiring.com/apply/1")
    v = verify(p, Net(f, store), today=TODAY)
    assert v.level == "fake" and any("registered 70 days ago" in r for r in v.reasons)
    n = len(f.calls)
    verify(p, Net(f, store), today=TODAY)
    assert sum("rdap" in c for c in f.calls[n:]) == 0


def test_old_company_website_is_real():
    f = FakeFetcher({"rdap.org": {"events": [{"eventAction": "registration",
                                             "eventDate": "2004-03-01T00:00:00Z"}]}})
    v = verify(P("https://careers.acmerobotics.com/jobs/1"), Net(f), today=TODAY)
    assert v.level == "real"


def test_helpers():
    assert registrable("jobs.acme.co.uk") == "acme.co.uk"
    assert registrable("careers.acme.com") == "acme.com"
    assert same_title("AI Engineering Intern", "AI Engineering Intern - Summer 2027")
    assert not same_title("AI Engineering Intern", "Senior Data Scientist")
