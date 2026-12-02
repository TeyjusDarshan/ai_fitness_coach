from datetime import datetime, timezone

from backend.plan_review.delivery import delivery_window


def utc(*args):
    return datetime(*args, tzinfo=timezone.utc)


# Asia/Kolkata is UTC+5:30: 08:00 local = 02:30Z, 20:00 local = 14:30Z.
def test_inside_window_sends_now():
    ready = utc(2026, 12, 2, 6, 0)  # 11:30 IST
    assert delivery_window(ready, "Asia/Kolkata") == (ready, utc(2026, 12, 2, 14, 30))


def test_before_eight_waits_for_eight():
    assert delivery_window(utc(2026, 12, 2, 1, 0), "Asia/Kolkata") == (utc(2026, 12, 2, 2, 30), utc(2026, 12, 2, 14, 30))


def test_after_twenty_goes_to_tomorrow():
    # 21:30 IST on the 2nd
    assert delivery_window(utc(2026, 12, 2, 16, 0), "Asia/Kolkata") == (utc(2026, 12, 3, 2, 30), utc(2026, 12, 3, 14, 30))


def test_exactly_twenty_is_outside():
    assert delivery_window(utc(2026, 12, 2, 14, 30), "Asia/Kolkata")[0] == utc(2026, 12, 3, 2, 30)


def test_exactly_eight_is_inside():
    ready = utc(2026, 12, 2, 2, 30)
    assert delivery_window(ready, "Asia/Kolkata")[0] == ready


def test_other_zone_uses_local_date():
    # 03:00Z on the 2nd is 22:00 on the 1st in New York (UTC-5): next window is the 2nd.
    after, by = delivery_window(utc(2026, 12, 2, 3, 0), "America/New_York")
    assert (after, by) == (utc(2026, 12, 2, 13, 0), utc(2026, 12, 3, 1, 0))


def test_bad_or_missing_zone_falls_back_to_kolkata():
    ready = utc(2026, 12, 2, 1, 0)
    expected = delivery_window(ready, "Asia/Kolkata")
    assert delivery_window(ready, "Not/AZone") == expected
    assert delivery_window(ready, None) == expected
    assert delivery_window(ready, "") == expected
