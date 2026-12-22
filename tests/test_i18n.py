"""UI i18n consistency checks (regex-based, no JS engine needed).

Enforces: all dictionaries define identical key sets, no duplicate keys, and every
key referenced from index.html (data-i18n* attributes) or a script (literal t() calls)
exists in the English dictionary. Dynamic keys built at runtime ("theme." + mode,
"state.engine." + s, ...) are covered by the key-set checks on the dictionaries.
"""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "app" / "web"

# One dictionary entry per line:   "some.key": "..." / function
KEY_RE = re.compile(r'^\s*"([^"]+)":', re.MULTILINE)
# Literal t("key") / t('key') calls in a script (not preceded by an identifier char).
T_CALL_RE = re.compile(r"""(?<![A-Za-z0-9_$])t\(\s*["']([^"']+)["']""")
# data-i18n, data-i18n-html, data-i18n-title, data-i18n-placeholder in index.html.
ATTR_RE = re.compile(r'data-i18n(?:-[a-z]+)*="([^"]+)"')

# All shipped UI dictionaries; a new language joins the checks by joining this tuple.
DICTS = ("en.js", "de.js", "it.js")


def scripts() -> list[Path]:
    """Every script of the UI, found by itself: a new file is checked without being listed.

    Without i18n.js, which defines t() and only names examples in its comments.
    """
    found = sorted(p for p in WEB.glob("*.js") if p.name != "i18n.js")
    assert WEB / "app.js" in found
    return found


def dict_keys(fname: str) -> list[str]:
    return KEY_RE.findall((WEB / "i18n" / fname).read_text(encoding="utf-8"))


def test_dictionaries_have_no_duplicate_keys():
    for fname in DICTS:
        keys = dict_keys(fname)
        dupes = {k for k in keys if keys.count(k) > 1}
        assert not dupes, f"{fname}: duplicate keys {sorted(dupes)}"


def test_dictionary_key_sets_are_identical():
    en = set(dict_keys("en.js"))
    for fname in DICTS[1:]:
        keys = set(dict_keys(fname))
        assert en == keys, (
            f"missing in {fname}: {sorted(en - keys)}; missing in en.js: {sorted(keys - en)}"
        )


def test_index_html_keys_exist_in_english_dictionary():
    en = set(dict_keys("en.js"))
    used = set(ATTR_RE.findall((WEB / "index.html").read_text(encoding="utf-8")))
    assert used, "no data-i18n* attributes found in index.html"
    assert used <= en, f"index.html references unknown keys: {sorted(used - en)}"


def test_placeholders_match_between_languages():
    # {name} placeholders must be the same set per key, or t() interpolation breaks
    # silently in one language.
    line_re = re.compile(r'^\s*"([^"]+)":(.*)$', re.MULTILINE)
    ph_re = re.compile(r"\{([a-z]+)\}")

    def placeholders(fname):
        text = (WEB / "i18n" / fname).read_text(encoding="utf-8")
        return {k: set(ph_re.findall(rest)) for k, rest in line_re.findall(text)}

    en = placeholders("en.js")
    for fname in DICTS[1:]:
        other = placeholders(fname)
        for key in en.keys() & other.keys():
            assert en[key] == other[key], (
                f"{key}: placeholders differ (en={sorted(en[key])}, {fname}={sorted(other[key])})"
            )


def test_app_js_keys_exist_in_english_dictionary():
    en = set(dict_keys("en.js"))
    src = (WEB / "app.js").read_text(encoding="utf-8")
    used = {k for k in T_CALL_RE.findall(src) if not k.endswith(".")}
    assert used, "no t() calls found in app.js"
    assert used <= en, f"app.js references unknown keys: {sorted(used - en)}"


def _both_dictionaries_define(prefix: str, names) -> list[str]:
    dicts = [set(dict_keys(f)) for f in DICTS]
    return [f"{prefix}{n}" for n in names if any(f"{prefix}{n}" not in d for d in dicts)]


def test_probe_status_keys_exist_in_both_dictionaries():
    """Every per-object probe status the backend can emit needs a UI label in every dictionary."""
    from app.ups import PROBE_STATUSES

    missing = _both_dictionaries_define("probe.st.", PROBE_STATUSES)
    assert not missing, f"probe statuses without a dictionary entry: {missing}"


def test_cluster_probe_status_keys_exist_in_both_dictionaries():
    """Every per-endpoint outcome of the cluster check needs a UI label in every dictionary."""
    from app.cluster import CLUSTER_PROBE_STATUSES

    missing = _both_dictionaries_define("cprobe.st.", CLUSTER_PROBE_STATUSES)
    assert not missing, f"cluster probe statuses without a dictionary entry: {missing}"


def test_node_state_keys_exist_in_both_dictionaries():
    """Every node-name verdict needs a UI label in every dictionary.

    The dashboard shows a chip for the three states that mean "does not match this API";
    the other two exist so the closed set stays labelled, exactly like the probe statuses.
    """
    from app.proxmox import NODE_STATES

    missing = _both_dictionaries_define("nodest.", NODE_STATES)
    assert not missing, f"node states without a dictionary entry: {missing}"


def test_probe_trigger_keys_exist_in_both_dictionaries():
    """Same for the trigger names a probe reports as unavailable on this device."""
    from app.ups import PROBE_TRIGGERS

    missing = _both_dictionaries_define("probe.trg.", PROBE_TRIGGERS)
    assert not missing, f"probe triggers without a dictionary entry: {missing}"


def test_source_type_keys_exist_in_both_dictionaries():
    """Every UPS source type needs a label in every dictionary (wizard dropdown + dashboard)."""
    from app.config import UPS_SOURCE_MODELS, UpsSourceType

    kinds = [t.value for t in UpsSourceType]
    assert sorted(kinds) == sorted(UPS_SOURCE_MODELS), "UpsSourceType and the model map drifted apart"
    missing = _both_dictionaries_define("src.", kinds)
    assert not missing, f"source types without a dictionary entry: {missing}"

    # The wizard dropdown is built in JS; a type missing there is unreachable in the UI.
    block = re.search(r"const SOURCE_TYPES = \[(.*?)\];", (WEB / "app.js").read_text(encoding="utf-8"))
    assert block, "SOURCE_TYPES not found in app.js"
    assert re.findall(r'\["([a-z]+)"', block.group(1)) == kinds


def test_manual_deep_links_resolve_in_both_manuals():
    """Every anchor the UI deep-links to must exist in manual.html *and* handbuch.html.

    The links are built from data-manual attributes (static markup and, for the per-type
    host hint, from a script), so a renamed section would silently land readers at the top
    of the document in one language only.
    """
    anchors = set()
    for path in (WEB / "index.html", *scripts()):
        src = path.read_text(encoding="utf-8")
        anchors |= set(re.findall(r'data-manual="([a-z0-9-]+)"', src))
        # Scripts also assign the attribute at runtime: doc.dataset.manual = … ? "a" : "b"
        for line in re.findall(r"dataset\.manual\s*=\s*(.+)", src):
            anchors |= set(re.findall(r'"([a-z0-9-]+)"', line))
    assert "token-pbs" in anchors and "token-pve" in anchors, "host hint links not detected"

    for manual in ("manual.html", "handbuch.html"):
        have = set(re.findall(r'id="([a-z0-9-]+)"', (WEB / manual).read_text(encoding="utf-8")))
        missing = sorted(a for a in anchors if a not in have)
        assert not missing, f"{manual} has no section for: {missing}"


def test_host_type_keys_exist_in_both_dictionaries():
    """Every shutdown target type needs a label + a help line in every dictionary."""
    from app.config import TARGET_MODELS, HostType

    kinds = [t.value for t in HostType]
    assert sorted(kinds) == sorted(TARGET_MODELS), "HostType and the model map drifted apart"
    missing = _both_dictionaries_define("htype.", kinds)
    # Two more dynamic keys per type: the hint next to the type field (setHint) and the
    # short label used where the full product name would blow up the column (hostTypeLabel).
    missing += _both_dictionaries_define("htype.", [f"{k}Short" for k in kinds])
    missing += _both_dictionaries_define("hint.h_type.", kinds)
    assert not missing, f"host types without a dictionary entry: {missing}"

    # The host dropdown is built in JS; a type missing there is unreachable in the UI.
    block = re.search(r"const HOST_TYPES = \[(.*?)\];", (WEB / "app.js").read_text(encoding="utf-8"))
    assert block, "HOST_TYPES not found in app.js"
    assert re.findall(r'\["([a-z]+)"', block.group(1)) == kinds


def test_snmp_mib_keys_exist_in_both_dictionaries():
    """Every selectable MIB needs a label in every dictionary (wizard dropdown + dashboard)."""
    from app.ups import PROFILES
    from app.config import SnmpMib

    kinds = [m.value for m in SnmpMib]
    # "auto" is a resolution mode, not a profile; every other member must have one.
    assert sorted(k for k in kinds if k != "auto") == sorted(PROFILES), \
        "SnmpMib and ups.PROFILES drifted apart"
    missing = _both_dictionaries_define("mib.", kinds)
    assert not missing, f"MIBs without a dictionary entry: {missing}"

    # The wizard dropdown is built in JS; a MIB missing there is unreachable in the UI.
    # re.S: the list is long enough to wrap in app.js.
    block = re.search(r"const SNMP_MIBS = \[(.*?)\];",
                      (WEB / "app.js").read_text(encoding="utf-8"), re.S)
    assert block, "SNMP_MIBS not found in app.js"
    # Digits allowed, unlike SOURCE_TYPES above: "rfc1628" carries its RFC number.
    assert re.findall(r'\["([a-z0-9_]+)"', block.group(1)) == kinds


def _select_values(select_id: str) -> list[str]:
    """The option values of a static <select> in index.html, in document order."""
    block = re.search(
        rf'<select id="{select_id}">(.*?)</select>',
        (WEB / "index.html").read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert block, f"{select_id} <select> not found in index.html"
    return re.findall(r'value="([a-z0-9_]+)"', block.group(1))


def _js_option_values(const_name: str) -> list[str]:
    """The values of a [["value", label], …] dropdown table in app.js, in order.

    Webhooks are rendered as cards (one per target), so their dropdowns are built in JS
    like SNMP_MIBS above rather than sitting in index.html as static markup.
    """
    block = re.search(
        rf"const {const_name} = \[(.*?)\];", (WEB / "app.js").read_text(encoding="utf-8")
    )
    assert block, f"{const_name} not found in app.js"
    return re.findall(r'\["([a-z0-9_]+)"', block.group(1))


def test_webhook_format_keys_exist_in_both_dictionaries():
    """Every payload format needs a renderer, a dropdown entry and labels in every dictionary."""
    from app.config import WebhookFormat
    from app.notify import FORMATTERS

    kinds = [f.value for f in WebhookFormat]
    assert sorted(kinds) == sorted(FORMATTERS), "WebhookFormat and notify.FORMATTERS drifted apart"
    # Label plus the help text shown below the dropdown (app.js builds that key dynamically).
    missing = _both_dictionaries_define("whfmt.", kinds) + _both_dictionaries_define(
        "hint.w_format.", kinds
    )
    assert not missing, f"formats without a dictionary entry: {missing}"
    assert _js_option_values("WEBHOOK_FORMATS") == kinds


def test_webhook_level_keys_exist_in_both_dictionaries():
    """The severity filter must offer exactly the severities the event log uses."""
    from app import db
    from app.config import WebhookLevel

    kinds = [lv.value for lv in WebhookLevel]
    assert kinds == [db.INFO, db.WARNING, db.CRITICAL], "WebhookLevel and db severities drifted apart"
    missing = _both_dictionaries_define("opt.sev_", kinds)
    assert not missing, f"levels without a dictionary entry: {missing}"
    assert _js_option_values("WEBHOOK_LEVELS") == kinds


def test_selftest_interval_options_match_the_backend():
    """The <select> in index.html must offer exactly config.SELFTEST_INTERVALS.

    HTML and Python constant are the one place where the selectable intervals can drift
    apart; a value the backend does not accept would be snapped back to 1440 on save.
    """
    from app.config import SELFTEST_INTERVALS

    block = re.search(
        r'<select id="selftest_interval_min"[^>]*>(.*?)</select>',
        (WEB / "index.html").read_text(encoding="utf-8"),
        re.DOTALL,
    )
    assert block, "selftest_interval_min <select> not found in index.html"
    values = [int(v) for v in re.findall(r'value="(\d+)"', block.group(1))]
    assert values == list(SELFTEST_INTERVALS)


def test_email_tls_keys_exist_in_both_dictionaries():
    from app.config import EmailTls

    kinds = [m.value for m in EmailTls]
    missing = _both_dictionaries_define("mailtls.", kinds)
    assert not missing, f"encryption modes without a dictionary entry: {missing}"


def test_every_script_uses_only_known_keys():
    """Not only app.js: every script in the folder, and the markup a script builds."""
    en = set(dict_keys("en.js"))
    for path in scripts():
        src = path.read_text(encoding="utf-8")
        used = {k for k in T_CALL_RE.findall(src) + ATTR_RE.findall(src) if not k.endswith(".")}
        assert used <= en, f"{path.name} references unknown keys: {sorted(used - en)}"


def test_every_simulation_step_kind_has_a_text():
    """The player words each step by its kind (sim.step.<kind>), simulation and replay."""
    import re

    # Since the simulation runs the real engine, both views get their steps from
    # trace.to_steps() — one place that names every kind.
    src = (WEB.parent / "trace.py").read_text(encoding="utf-8")
    kinds = set(re.findall(r'snap\(\s*[^,]+,\s*"([a-z_]+)"', src)) | {"end"}
    assert {"event", "restart", "end"} <= kinds, kinds
    missing = _both_dictionaries_define("sim.step.", sorted(kinds))
    assert not missing, f"step kinds without a text: {missing}"
