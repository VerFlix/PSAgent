"""Zeitachse (#288): Ausschnitt aus ganzen Wochen und Balken in Prozent."""

from datetime import date, timedelta

import pytest

from core.axis import Axis, Strip, parse_day

DAY = timedelta(days=1)
TODAY = date(2026, 12, 30)  # Mittwoch, KW 53


def test_starts_two_weeks_before_today_on_a_monday() -> None:
    axis = Axis.around(TODAY, 5)

    assert (axis.first, axis.last) == (date(2026, 12, 14), date(2027, 1, 17))
    assert [week.number for week in axis.weeks] == [51, 52, 53, 1, 2]
    assert axis.weeks[-1].last == axis.last


def test_a_chosen_day_is_in_the_first_week() -> None:
    axis = Axis.around(TODAY, 5, date(2027, 3, 14))

    assert axis.first == date(2027, 3, 8)
    assert axis.now == ""  # heute liegt nicht im Ausschnitt


@pytest.mark.parametrize("day", [date.min, date.max, date(1999, 12, 31), date(2100, 1, 1)])
def test_senseless_days_show_today(day: date) -> None:
    assert Axis.around(TODAY, 5, day) == Axis.around(TODAY, 5)


@pytest.mark.parametrize("value", ["", "morgen", "2026-02-30", "1999-12-31", "2100-01-01"])
def test_only_sensible_days_from_the_address(value: str) -> None:
    assert parse_day(value) is None
    assert parse_day("2026-12-30") == TODAY


def test_days_are_equally_wide() -> None:
    axis = Axis.around(TODAY, 2, TODAY)  # 14 Tage ab Montag, 28.12.

    assert axis.lane(("lent", TODAY, TODAY)).strips == (Strip("14.286%", "7.143%", "lent"),)
    assert axis.now == "17.857%"  # Mitte des dritten Tages
    assert axis.week_lines == ["50.000%"]
    assert len(axis.day_lines) == 12
    assert [strip.x for strip in axis.weekends] == ["35.714%", "85.714%"]
    assert {strip.width for strip in axis.weekends} == {"14.286%"}


def test_bars_reach_over_the_edge_when_they_go_on() -> None:
    """Die runde Ecke liegt dann außerhalb; der Balken wirkt abgeschnitten."""
    axis = Axis.around(TODAY, 1, TODAY)

    [bar] = axis.lane(("lent", TODAY - 90 * DAY, TODAY + 90 * DAY)).strips

    assert (bar.x, bar.width) == ("-14.286%", "128.571%")


def test_a_period_out_of_sight_becomes_a_link() -> None:
    axis = Axis.around(TODAY, 1, TODAY)

    before = axis.lane(("lent", axis.first - 5 * DAY, axis.first - DAY))
    after = axis.lane(("reserved", axis.last + DAY, axis.last + 3 * DAY))

    assert before.strips == () and before.earlier == axis.first - 5 * DAY
    assert after.strips == () and after.later == axis.last + DAY
    assert axis.lane(("lent", axis.last, axis.last + DAY)).later is None


def test_only_the_visible_part_of_several_bars_is_drawn() -> None:
    axis = Axis.around(TODAY, 1, TODAY)
    start = axis.first - 9 * DAY

    lane = axis.lane(("late", start, TODAY), ("lent", start, axis.first - DAY))

    assert [strip.kind for strip in lane.strips] == ["late"]
    assert lane.earlier is None


def test_strips_leave_out_what_is_not_in_sight() -> None:
    axis = Axis.around(TODAY, 1, TODAY)
    seen, before = ("lent", TODAY, TODAY), ("late", date(2026, 12, 1), date(2026, 12, 27))

    assert [strip.kind for strip in axis.strips(before, seen)] == ["lent"]
    assert axis.strips(before) == axis.strips() == ()


def test_the_chosen_period_is_marked() -> None:
    axis = Axis(date(2026, 12, 28), 1, TODAY, chosen=(TODAY, TODAY + DAY))

    assert axis.wanted == (Strip("28.571%", "28.571%", "wanted"),)
    assert Axis.around(TODAY, 1).wanted == ()
