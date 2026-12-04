"""The appliance's time zone in what people read (#55)."""

from datetime import datetime, timezone

from app import localtime, notify


def test_zone_name_prefers_tz_and_ignores_bare_abbreviations(monkeypatch):
    monkeypatch.setenv("TZ", "Australia/Brisbane")
    assert localtime.zone_name() == "Australia/Brisbane"
    monkeypatch.setenv("TZ", ":/usr/share/zoneinfo/Europe/Berlin")
    assert localtime.zone_name() == "Europe/Berlin"
    monkeypatch.setenv("TZ", "UTC")
    assert localtime.zone_name() == "UTC"
    # "CET" is no IANA name: the browser could not use it, so it is not passed on.
    monkeypatch.setenv("TZ", "CET")
    assert localtime.zone_name() != "CET"


def test_format_local_is_iso_with_offset():
    text = localtime.format_local(datetime(2026, 12, 3, 22, 29, 13, tzinfo=timezone.utc))
    # The exact wall clock depends on the test machine's zone; the shape does not.
    date, clock, *rest = text.split(" ")
    assert len(date) == 10 and date[4] == "-" and date[7] == "-"
    assert len(clock) == 8 and clock.count(":") == 2
    assert rest, "the offset (or zone) is always named"


def test_webhook_time_fact_and_placeholders_are_local_with_utc_kept():
    facts = dict(notify._facts({"appliance": {"version": "x"}}))
    assert "UTC" not in facts["Time"] or localtime.utc_offset_s() == 0
    values = notify._placeholders("s", "b", "info", {"appliance": {}})
    assert values["timestamp_utc"].endswith("+00:00")
    # Local ISO 8601 with an explicit offset, so a parser still knows the instant.
    assert values["timestamp"][-6] in "+-" and values["timestamp"][-3] == ":"
