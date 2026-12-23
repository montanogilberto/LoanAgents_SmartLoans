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
