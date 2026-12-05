from datetime import date

import pytest

from jobassist.keyexpiry import KEYS_URL, key_status, parse_expiry

TODAY = date(2026, 12, 4)


def at(days_left):
    return key_status(date.fromordinal(TODAY.toordinal() + days_left), TODAY)


def test_unknown_when_not_set():
    s = key_status(None, TODAY)
    assert s.level == "unknown" and s.alert_key is None and "not set" in s.summary


@pytest.mark.parametrize("days,level,threshold", [
    (30, "ok", None), (8, "ok", None),
    (7, "warn", 7), (6, "warn", 7), (4, "warn", 7),
    (3, "warn", 3), (2, "warn", 3),
    (1, "warn", 1),
    (0, "expired", 0), (-5, "expired", 0),
])
def test_windows(days, level, threshold):
    s = at(days)
    assert s.level == level and s.threshold == threshold
    assert s.days_left == days


def test_each_threshold_alerts_once_but_expired_every_run():
    expires = date(2026, 12, 20)

    def on(day):
        return key_status(expires, date(2026, 12, day))

    # 6 and 4 days left fall in the same (7-day) window -> same key, sent once;
    # a run that missed day 13 still warns on day 14
    assert on(14).alert_key == on(16).alert_key == "key-expiry:2026-12-20:7"
    assert len({on(13).alert_key, on(17).alert_key, on(19).alert_key}) == 3
    assert on(20).alert_key is None and on(22).alert_key is None


def test_new_expiry_date_resets_warnings():
    a = key_status(date(2026, 12, 10), TODAY)
    b = key_status(date(2027, 1, 9), date(2027, 1, 3))
    assert a.alert_key != b.alert_key


def test_messages_include_rotation_steps():
    for s in (at(3), at(0)):
        msg = s.message()
        assert KEYS_URL in msg and "ANTHROPIC_KEY_EXPIRES" in msg and ".env" in msg
    assert "1 day" in at(1).message() and "1 days" not in at(1).message()


def test_parse_expiry():
    assert parse_expiry("2027-01-03") == date(2027, 1, 3)
    assert parse_expiry("") is None and parse_expiry("next month") is None
