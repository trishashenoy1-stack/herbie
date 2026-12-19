"""Pure time math: no database, no clock. Times are built from minute offsets for clarity."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from herbie.sessions import (
    Mode,
    Pause,
    Session,
    active_seconds,
    countdown_completed_at,
    focused_intervals,
    focused_seconds,
    focused_seconds_by_day,
    pomodoro_state,
    snapshot,
)

T0 = datetime(2026, 12, 19, 9, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def pause(start: float, end: float | None) -> Pause:
    return Pause(at(start), at(end) if end is not None else None)


def stopwatch(*pauses: Pause, ended: float | None = None) -> Session:
    return Session(
        "Math",
        Mode.STOPWATCH,
        T0,
        ended_at=at(ended) if ended is not None else None,
        pauses=pauses,
    )


def countdown(target: int, *pauses: Pause) -> Session:
    return Session("Math", Mode.COUNTDOWN, T0, target_minutes=target, pauses=pauses)


def pomodoro(*pauses: Pause, focus: int = 25, brk: int = 5) -> Session:
    return Session("Math", Mode.POMODORO, T0, focus_minutes=focus, break_minutes=brk, pauses=pauses)


def minutes(seconds: float) -> float:
    return seconds / 60


# ------------------------------------------------------------------ pauses


class TestPauses:
    def test_no_pauses(self):
        assert minutes(focused_seconds(stopwatch(), at(42))) == 42

    def test_single_pause_excluded(self):
        s = stopwatch(pause(10, 15))
        assert minutes(focused_seconds(s, at(60))) == 55

    def test_multiple_pauses(self):
        s = stopwatch(pause(10, 15), pause(20, 22), pause(50, 58))
        assert minutes(focused_seconds(s, at(60))) == 60 - 5 - 2 - 8

    def test_open_pause_freezes_time(self):
        s = stopwatch(pause(10, 15), pause(30, None))
        assert minutes(focused_seconds(s, at(31))) == 25
        assert minutes(focused_seconds(s, at(500))) == 25

    def test_pause_order_in_storage_does_not_matter(self):
        s = stopwatch(pause(50, 58), pause(10, 15))
        assert minutes(focused_seconds(s, at(60))) == 47

    def test_back_to_back_pauses(self):
        s = stopwatch(pause(10, 20), pause(20, 30))
        assert minutes(focused_seconds(s, at(60))) == 40

    def test_overlapping_pauses_not_double_counted(self):
        s = stopwatch(pause(10, 30), pause(20, 40))
        assert minutes(focused_seconds(s, at(60))) == 30

    def test_pause_at_session_start(self):
        s = stopwatch(pause(0, 5))
        assert minutes(focused_seconds(s, at(20))) == 15

    def test_ended_session_ignores_now(self):
        s = stopwatch(pause(10, 15), ended=40)
        assert minutes(focused_seconds(s, at(40))) == 35
        assert minutes(focused_seconds(s, at(9999))) == 35

    def test_open_pause_closed_by_session_end(self):
        s = stopwatch(pause(30, None), ended=40)
        assert minutes(focused_seconds(s, at(100))) == 30

    def test_pause_after_end_is_ignored(self):
        s = stopwatch(pause(50, 55), ended=40)
        assert minutes(focused_seconds(s, at(100))) == 40

    def test_focused_intervals_are_wall_clock_runs(self):
        s = stopwatch(pause(10, 15), pause(30, 35))
        assert focused_intervals(s, at(40)) == [
            (at(0), at(10)),
            (at(15), at(30)),
            (at(35), at(40)),
        ]

    def test_sub_second_precision(self):
        s = stopwatch(Pause(T0 + timedelta(seconds=1.5), T0 + timedelta(seconds=2.25)))
        assert focused_seconds(s, T0 + timedelta(seconds=10)) == pytest.approx(9.25)

    def test_snapshot_reports_paused_and_focused(self):
        snap = snapshot(stopwatch(pause(10, 15), pause(30, None)), at(40))
        assert snap["status"] == "paused"
        assert snap["elapsed_seconds"] == 40 * 60
        assert snap["paused_seconds"] == 15 * 60
        assert snap["focused_seconds"] == 25 * 60


# ------------------------------------------------------------------ countdown


class TestCountdown:
    def test_partial(self):
        s = countdown(50)
        assert minutes(focused_seconds(s, at(20))) == 20
        assert snapshot(s, at(20))["remaining_seconds"] == 30 * 60

    def test_capped_at_target(self):
        assert minutes(focused_seconds(countdown(50), at(80))) == 50

    def test_completion_time_without_pauses(self):
        assert countdown_completed_at(countdown(50), at(49)) is None
        assert countdown_completed_at(countdown(50), at(50)) == at(50)
        assert countdown_completed_at(countdown(50), at(90)) == at(50)

    def test_pauses_push_completion_later(self):
        s = countdown(50, pause(10, 20), pause(30, 35))
        assert countdown_completed_at(s, at(64)) is None
        assert countdown_completed_at(s, at(70)) == at(65)
        assert minutes(focused_seconds(s, at(70))) == 50

    def test_never_completes_while_paused(self):
        s = countdown(50, pause(40, None))
        assert countdown_completed_at(s, at(1000)) is None
        assert snapshot(s, at(1000))["remaining_seconds"] == 10 * 60


# ------------------------------------------------------------------ pomodoro


class TestPomodoro:
    def test_first_focus_block(self):
        s = pomodoro()
        st = pomodoro_state(s, at(10))
        assert (st.phase, st.cycle, st.completed_cycles) == ("focus", 1, 0)
        assert minutes(st.phase_remaining_seconds) == 15
        assert minutes(focused_seconds(s, at(10))) == 10

    def test_break_does_not_count(self):
        s = pomodoro()
        st = pomodoro_state(s, at(27))
        assert (st.phase, st.cycle, st.completed_cycles) == ("break", 1, 1)
        assert minutes(st.phase_remaining_seconds) == 3
        assert minutes(focused_seconds(s, at(27))) == 25

    def test_exact_boundaries(self):
        s = pomodoro()
        assert pomodoro_state(s, at(25)).phase == "break"
        st = pomodoro_state(s, at(30))
        assert (st.phase, st.cycle) == ("focus", 2)
        assert minutes(st.phase_remaining_seconds) == 25

    def test_many_cycles(self):
        s = pomodoro()
        # 4 full cycles (120 min) + 10 min into the 5th focus block
        assert minutes(focused_seconds(s, at(130))) == 4 * 25 + 10
        st = pomodoro_state(s, at(130))
        assert (st.phase, st.cycle, st.completed_cycles) == ("focus", 5, 4)

    def test_snapshot_break_seconds(self):
        snap = snapshot(pomodoro(), at(62))
        assert snap["focused_seconds"] == 50 * 60 + 2 * 60
        assert snap["pomodoro"]["break_seconds"] == 10 * 60

    def test_custom_lengths(self):
        s = pomodoro(focus=50, brk=10)
        assert minutes(focused_seconds(s, at(55))) == 50
        assert pomodoro_state(s, at(55)).phase == "break"
        assert minutes(focused_seconds(s, at(70))) == 60

    def test_manual_pause_freezes_the_pomodoro_clock(self):
        # Pause 10 min during the first focus block: everything shifts by 10.
        s = pomodoro(pause(20, 30))
        st = pomodoro_state(s, at(30))
        assert (st.phase, minutes(st.phase_remaining_seconds)) == ("focus", 5)
        assert pomodoro_state(s, at(35)).phase == "break"
        assert minutes(focused_seconds(s, at(40))) == 25

    def test_pause_during_break_freezes_break(self):
        s = pomodoro(pause(27, 40))
        st = pomodoro_state(s, at(40))
        assert (st.phase, minutes(st.phase_remaining_seconds)) == ("break", 3)
        assert pomodoro_state(s, at(43)).phase == "focus"
        assert minutes(focused_seconds(s, at(50))) == 25 + 7

    def test_break_intervals_are_cut_out_of_wall_time(self):
        assert focused_intervals(pomodoro(), at(40)) == [(at(0), at(25)), (at(30), at(40))]

    def test_pause_and_break_combine(self):
        # Focus 0-10, pause 10-15, focus 15-30, break 30-35, focus 35-40
        assert focused_intervals(pomodoro(pause(10, 15)), at(40)) == [
            (at(0), at(10)),
            (at(15), at(30)),
            (at(35), at(40)),
        ]

    def test_ending_during_break(self):
        s = Session("Math", Mode.POMODORO, T0, ended_at=at(28), focus_minutes=25, break_minutes=5)
        assert minutes(focused_seconds(s, at(100))) == 25


# ------------------------------------------------------------------ midnight


LA = ZoneInfo("America/Los_Angeles")
NY = ZoneInfo("America/New_York")


def local(tz, y, mo, d, h, mi=0) -> datetime:
    return datetime(y, mo, d, h, mi, tzinfo=tz)


class TestMidnight:
    def test_stopwatch_split_across_midnight(self):
        s = Session("Math", Mode.STOPWATCH, local(LA, 2026, 12, 19, 23, 30))
        by_day = focused_seconds_by_day(s, local(LA, 2026, 12, 20, 0, 45), LA)
        assert by_day == {date(2026, 12, 19): 30 * 60, date(2026, 12, 20): 45 * 60}

    def test_split_uses_local_day_not_utc(self):
        # 15:00-17:00 in LA is 23:00-01:00 UTC: one local day, though UTC crosses midnight.
        s = Session("Math", Mode.STOPWATCH, local(LA, 2026, 12, 19, 15))
        by_day = focused_seconds_by_day(s, local(LA, 2026, 12, 19, 17), LA)
        assert by_day == {date(2026, 12, 19): 2 * 3600}

    def test_pause_spanning_midnight(self):
        start = local(LA, 2026, 12, 19, 23, 0)
        s = Session(
            "Math",
            Mode.STOPWATCH,
            start,
            pauses=(Pause(local(LA, 2026, 12, 19, 23, 50), local(LA, 2026, 12, 20, 0, 20)),),
        )
        by_day = focused_seconds_by_day(s, local(LA, 2026, 12, 20, 1, 0), LA)
        assert by_day == {date(2026, 12, 19): 50 * 60, date(2026, 12, 20): 40 * 60}

    def test_pomodoro_break_straddling_midnight(self):
        # Start 23:00. Focus 23:00-23:25, break 23:25-23:30, focus 23:30-23:55,
        # break 23:55-00:00, focus 00:00-00:25 ... ends at 00:40 (in break 00:25-00:30,
        # then focus 00:30-00:40).
        s = Session(
            "Math",
            Mode.POMODORO,
            local(NY, 2026, 12, 19, 23),
            focus_minutes=25,
            break_minutes=5,
        )
        by_day = focused_seconds_by_day(s, local(NY, 2026, 12, 20, 0, 40), NY)
        assert by_day == {date(2026, 12, 19): 50 * 60, date(2026, 12, 20): 35 * 60}

    def test_countdown_finishing_after_midnight(self):
        s = Session("Math", Mode.COUNTDOWN, local(NY, 2026, 12, 31, 23, 40), target_minutes=50)
        now = local(NY, 2027, 1, 1, 3)
        assert countdown_completed_at(s, now) == local(NY, 2027, 1, 1, 0, 30)
        by_day = focused_seconds_by_day(s, now, NY)
        assert by_day == {date(2026, 12, 31): 20 * 60, date(2027, 1, 1): 30 * 60}

    def test_multi_day_session(self):
        s = Session("Math", Mode.STOPWATCH, local(NY, 2026, 12, 19, 22))
        by_day = focused_seconds_by_day(s, local(NY, 2026, 12, 21, 2), NY)
        assert by_day == {
            date(2026, 12, 19): 2 * 3600,
            date(2026, 12, 20): 24 * 3600,
            date(2026, 12, 21): 2 * 3600,
        }

    def test_day_totals_sum_to_focused_total(self):
        s = Session(
            "Math",
            Mode.POMODORO,
            local(NY, 2026, 12, 19, 22, 17),
            focus_minutes=25,
            break_minutes=5,
            pauses=(Pause(local(NY, 2026, 12, 19, 23, 58), local(NY, 2026, 12, 20, 0, 9)),),
        )
        now = local(NY, 2026, 12, 20, 1, 33)
        assert sum(focused_seconds_by_day(s, now, NY).values()) == pytest.approx(
            focused_seconds(s, now)
        )

    def test_dst_spring_forward_counts_real_time(self):
        # 2026-03-08 01:30 to 03:30 New York local is only 1 real hour (clocks jump 2->3).
        s = Session("Math", Mode.STOPWATCH, local(NY, 2026, 3, 8, 1, 30))
        now = local(NY, 2026, 3, 8, 3, 30)
        assert focused_seconds(s, now) == 3600
        assert focused_seconds_by_day(s, now, NY) == {date(2026, 3, 8): 3600}

    def test_active_seconds_ignores_tz_of_inputs(self):
        s = Session("Math", Mode.STOPWATCH, local(LA, 2026, 12, 19, 23))
        assert active_seconds(s, datetime(2026, 12, 20, 8, 0, tzinfo=UTC)) == 3600
