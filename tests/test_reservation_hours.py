"""get_reservation_hours names each weekday: with only dayOfWeek, the model told customers
Wednesday's hours for Tuesday and the other way round (production, 2026-12-23)."""
import tools.backend_api as api

WEEK = [{"dayOfWeek": d, "openTime": "10:00", "closeTime": "21:00"} for d in range(7)]


def test_every_day_carries_its_name(monkeypatch):
    monkeypatch.setattr(api, "_post", lambda path, body: {"result": [{"reservationHours": WEEK}]})
    rows = api.get_reservation_hours(1)
    assert [r["weekday"] for r in rows] == [
        "lunes", "martes", "miércoles", "jueves", "viernes", "sábado", "domingo"]
    assert [r["dayOfWeek"] for r in rows] == list(range(7))  # the voice call still reads the number


def test_break_and_missing_days_pass_through(monkeypatch):
    row = {"dayOfWeek": 2, "openTime": "10:00", "closeTime": "18:00", "breakStart": "13:30", "breakEnd": "14:00"}
    monkeypatch.setattr(api, "_post", lambda path, body: {"result": [{"reservationHours": [row]}]})
    assert api.get_reservation_hours(1) == [{"weekday": "miércoles", **row}]


def test_no_hours_registered(monkeypatch):
    monkeypatch.setattr(api, "_post", lambda path, body: {"result": []})
    assert api.get_reservation_hours(1) == []


def _row(day, close="21:00", **extra):
    return {"dayOfWeek": day, "openTime": "10:00", "closeTime": close, **extra}


def test_week_summary_never_hides_the_day_that_closes_earlier(monkeypatch):
    pause = {"breakStart": "13:30", "breakEnd": "14:00"}
    rows = [_row(0, **pause), _row(1, **pause), _row(2, "13:30"), _row(3, **pause), _row(4, **pause), _row(5, "17:00")]
    monkeypatch.setattr(api, "_post", lambda path, body: {"result": [{"reservationHours": rows}]})
    hours = api.get_opening_hours(1)
    assert hours["weekSummary"] == [
        "lunes, martes, jueves y viernes: 10:00 a.m. a 9:00 p.m. (cerrado de 1:30 p.m. a 2:00 p.m.)",
        "miércoles: 10:00 a.m. a 1:30 p.m.",
        "sábado: 10:00 a.m. a 5:00 p.m.",
        "domingo: cerrado"]
    assert len(hours["days"]) == 6


def test_no_hours_is_not_a_closed_week(monkeypatch):
    monkeypatch.setattr(api, "_post", lambda path, body: {"result": []})
    assert api.get_opening_hours(1) == {"days": [], "weekSummary": []}


def test_noon_and_midnight():
    assert [api._clock(t) for t in ("00:00", "12:00", "12:30", "09:05")] == [
        "12:00 a.m.", "12:00 p.m.", "12:30 p.m.", "9:05 a.m."]
