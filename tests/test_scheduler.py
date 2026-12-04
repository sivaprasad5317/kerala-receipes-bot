from datetime import time, timedelta

import pytest

from app import scheduler as sch
from fakes import dt

SLOTS = [time(13, 0), time(19, 30)]


# ---- slots -------------------------------------------------------------------
def test_parse_slots_sorts_and_dedupes():
    assert sch.parse_slots("19:30, 13:00,13:00") == SLOTS
    assert sch.parse_slots("7:05") == [time(7, 5)]


@pytest.mark.parametrize("bad", ["", "25:00", "13:60", "1pm", "13-00", "13:00,abc"])
def test_parse_slots_rejects_bad_input(bad):
    with pytest.raises(ValueError):
        sch.parse_slots(bad)


def test_slot_datetimes_span_days():
    got = sch.slot_datetimes(SLOTS, dt(7, 14), dt(8, 20))
    assert got == [dt(7, 19, 30), dt(8, 13), dt(8, 19, 30)]


# ---- rolling 24h counter ----------------------------------------------------
def test_rolling_count_window_edges():
    now = dt(8, 13)
    times = [dt(7, 13), dt(7, 13, 1), dt(8, 9), dt(8, 13), dt(8, 13, 1)]
    # exactly 24h ago is outside; future is outside
    assert sch.rolling_count(times, now) == 3


def test_rolling_counts_manual_and_auto_posts_together():
    posted = [dt(7, 13), dt(7, 16, 45)]  # slot post + a manual /post now
    assert not sch.can_post_now(posted, dt(7, 18), 2)
    assert sch.can_post_now(posted, dt(8, 13, 1), 2)


def test_next_time_allowed():
    posted = [dt(7, 13), dt(7, 19, 30)]
    assert sch.next_time_allowed(posted, dt(7, 20), 2) == dt(8, 13, 1)
    assert sch.next_time_allowed([], dt(7, 20), 2) == dt(7, 20)


def test_hard_cap_applies_whatever_the_setting():
    assert sch.effective_limit(100) == 25
    assert sch.effective_limit(0) == 1
    posted = [dt(7, 0) + timedelta(minutes=10 * i) for i in range(25)]
    assert not sch.can_post_now(posted, dt(7, 5), 100)


# ---- scheduling & rollover --------------------------------------------------
def test_assigns_next_free_slots_today():
    assert sch.assign_slots(2, [], dt(7, 10), SLOTS, 2) == [dt(7, 13), dt(7, 19, 30)]


def test_extra_items_roll_over_to_next_day():
    got = sch.assign_slots(5, [], dt(7, 10), SLOTS, 2)
    assert got == [dt(7, 13), dt(7, 19, 30), dt(8, 13), dt(8, 19, 30), dt(9, 13)]


def test_limit_below_slot_count_rolls_over_daily():
    got = sch.assign_slots(3, [], dt(7, 10), SLOTS, 1)
    assert got == [dt(7, 13), dt(8, 13), dt(9, 13)]


def test_manual_post_uses_up_todays_quota():
    # A manual post at 12:00 plus the 13:00 slot fills today's 2; 19:30 rolls to tomorrow.
    got = sch.assign_slots(2, [dt(7, 12)], dt(7, 12, 30), SLOTS, 2)
    assert got == [dt(7, 13), dt(8, 13)]


def test_full_day_rolls_everything():
    posted = [dt(7, 13), dt(7, 19, 30)]
    assert sch.assign_slots(1, posted, dt(7, 20), SLOTS, 2) == [dt(8, 13)]


def test_late_cron_run_still_posts_slot_within_grace():
    # Run at 13:20: the 13:00 slot hasn't been used, so it's still due.
    assert sch.assign_slots(1, [], dt(7, 13, 20), SLOTS, 2) == [dt(7, 13)]


def test_used_slot_is_not_reused():
    assert sch.assign_slots(1, [dt(7, 13)], dt(7, 13, 20), SLOTS, 2) == [dt(7, 19, 30)]


def test_slot_older_than_grace_is_skipped():
    assert sch.assign_slots(1, [], dt(7, 15), SLOTS, 2) == [dt(7, 19, 30)]


def test_cron_delay_does_not_push_tomorrow_back():
    # Yesterday's posts are logged at slot times, so tomorrow's 13:00 is still free at 13:05.
    posted = [dt(7, 13), dt(7, 19, 30)]
    assert sch.assign_slots(2, posted, dt(8, 13, 5), SLOTS, 2) == [dt(8, 13), dt(8, 19, 30)]


def test_raising_limit_pulls_items_forward():
    assert sch.assign_slots(3, [], dt(7, 10), SLOTS, 1)[1] == dt(8, 13)
    assert sch.assign_slots(3, [], dt(7, 10), SLOTS + [time(16, 0)], 3) == [dt(7, 13), dt(7, 16), dt(7, 19, 30)]


def test_post_log_roundtrip_prunes_old_entries():
    now = dt(9, 12)
    text = sch.format_post_log([dt(6, 13), dt(8, 13), dt(9, 11)], now)
    assert sch.parse_post_log(text) == [dt(8, 13), dt(9, 11)]
