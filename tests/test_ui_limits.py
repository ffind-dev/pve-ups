"""The ranges the settings page checks have to be the ones the backend accepts.

The backend replaces a value outside its range by the default and only the log says so.
The page therefore refuses such a value before it is sent (LIMITS in settings.js). Stricter
than the backend it would lock out settings that are in use; laxer, it would call something
saved that is not.
"""

import re
from pathlib import Path

import pytest
from pydantic import ValidationError

from app.config import (AppConfig, ApcupsdConfig, EmailConfig, HistoryConfig, NutConfig,
                        NutPowerOff, SnmpConfig, SshHostConfig, Thresholds, UpsThresholdOverride)

SETTINGS_JS = (Path(__file__).resolve().parents[1] / "app" / "web" / "settings.js").read_text("utf-8")

# control -> where its value ends up
FIELDS = {
    "u_port": (SnmpConfig, "port"), "u_timeout": (SnmpConfig, "timeout_s"),
    "u_retries": (SnmpConfig, "retries"), "u_nominal_w": (NutConfig, "nominal_power_w"),
    "u_poff_delay": (NutPowerOff, "delay_s"),
    "o_obs": (UpsThresholdOverride, "on_battery_seconds"),
    "o_rbm": (UpsThresholdOverride, "runtime_below_minutes"),
    "o_cbp": (UpsThresholdOverride, "charge_below_percent"),
    "o_clm": (UpsThresholdOverride, "comm_loss_shutdown_after_min"),
    "h_ssh_port": (SshHostConfig, "port"), "m_port": (EmailConfig, "port"),
    "selftest_hour": (AppConfig, "selftest_hour"),
    "hist_retention_days": (HistoryConfig, "retention_days"),
}
REQUIRED = {SshHostConfig: {"name": "x"}}


def limits() -> dict[str, tuple[float, float | None]]:
    block = re.search(r"const LIMITS = \{(.*?)\n\};", SETTINGS_JS, re.S)[1]
    return {name: (float(low), None if high == "null" else float(high))
            for name, low, high in re.findall(r"(\w+): \[([\d.]+), ([\d.]+|null)\]", block)}


def target(control):
    if control.startswith("th_"):
        return Thresholds, control[3:]
    return FIELDS[control]


def accepts(model, field, value) -> bool:
    """Whether this value is stored as it is, not refused and not replaced."""
    number = int(value) if value == int(value) else value
    try:
        return getattr(model(**REQUIRED.get(model, {}), **{field: number}), field) == number
    except ValidationError:
        return False


def test_every_limit_is_checked_here():
    found = limits()
    assert len(found) > 20
    assert {c for c in found if not c.startswith("th_")} == FIELDS.keys()


@pytest.mark.parametrize("control", limits())
def test_a_range_ends_where_the_backend_ends_it(control):
    low, high = limits()[control]
    model, field = target(control)
    step = 0.1 if control == "u_timeout" else 1
    assert accepts(model, field, low), "the lowest value cannot be saved"
    assert not accepts(model, field, round(low - step, 1)), "a lower value works as well"
    if high is not None:
        assert accepts(model, field, high), "the highest value cannot be saved"
        assert not accepts(model, field, high + 1), "a higher value works as well"


def test_the_apcupsd_timeout_has_its_own_limit():
    top = int(re.search(r"const APCUPSD_TIMEOUT_MAX = (\d+);", SETTINGS_JS)[1])
    assert accepts(ApcupsdConfig, "timeout_s", top) and not accepts(ApcupsdConfig, "timeout_s", top + 1)
