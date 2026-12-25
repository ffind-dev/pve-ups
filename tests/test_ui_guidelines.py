"""Rules that keep the interface one interface.

Colours, sizes and corners are values at the top of style.css; everything else uses them.
Each of these checks stands for something that crept into the old interface one harmless
line at a time.
"""

import re
from pathlib import Path

WEB = Path(__file__).resolve().parents[1] / "app" / "web"
MANUALS = ("manual.html", "handbuch.html")
SCRIPTS = sorted(WEB.glob("*.js"))
INDEX = (WEB / "index.html").read_text("utf-8")
STYLE = (WEB / "style.css").read_text("utf-8")
SOURCES = {"index.html": INDEX, **{p.name: p.read_text("utf-8") for p in SCRIPTS}}
RULES = STYLE.split("/* ===== 2.")[1]
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b(?!\")|\b(?:rgba?|hsla?)\(")

ICONS = dict(re.findall(r'<symbol id="(i-[a-z]+)"(.*?)</symbol>', INDEX))
DICTS = {name: dict(re.findall(r'^\s*"([^"]+)":\s*"(.*)",?\s*$', (WEB / "i18n" / f"{name}.js").read_text("utf-8"), re.M))
         for name in ("en", "de", "it")}


def lines(text, pattern):
    return [f"{n}: {line.strip()[:100]}" for n, line in enumerate(text.splitlines(), 1)
            if re.search(pattern, line)]


def test_colours_are_only_defined_at_the_top():
    assert not lines(RULES, COLOUR)
    for name, src in SOURCES.items():
        # "#abc" is also how an element is addressed; a colour stands behind a colon or "=".
        assert not lines(src, r'(?:[:=]\s*"?)#[0-9a-fA-F]{3}(?:[0-9a-fA-F]{3})?["; ]'), name


def test_sizes_and_corners_come_from_the_values():
    sizes = re.findall(r"font(?:-size)?:\s*([^;}]+)", RULES)
    assert not [s for s in sizes if "var(--fs" not in s and s.strip() != "inherit"]
    corners = re.findall(r"border-radius:\s*([^;}]+)", RULES)
    # A filled part inside a bordered box follows the inner edge of that border.
    corners = [c.replace("calc(var(--r) - 1px)", "inner") for c in corners]
    assert {c for value in corners for c in value.split()} <= {"var(--r)", "var(--round)", "inner", "0", "1px"}


def test_no_styling_in_the_markup():
    allowed = re.compile(r'style="(?:width:\$\{|fill:var\(--)')
    for name, src in SOURCES.items():
        assert not [x for x in re.findall(r'style="[^"]{0,40}"?', src) if not allowed.match(x)], name


def test_explanations_are_no_browser_tooltips():
    # They do not open on touch or by keyboard, cannot be styled and are easily missed.
    for name, src in SOURCES.items():
        assert not lines(src, r'[ "]title="|\.title\s*='), name


def test_every_icon_exists_and_is_used():
    everything = "\n".join(SOURCES.values())
    used = set(re.findall(r'["#](i-[a-z]+)\b', re.sub(r"<symbol id=\"i-[a-z]+\"", "", everything)))
    assert used == ICONS.keys()


def test_the_interface_talks_to_nobody_else():
    foreign = {u for src in (*SOURCES.values(), STYLE)
               for u in re.findall(r"""https?://[^\s"'`<>)]+""", src)}
    allowed = ("http://www.w3.org/", "https://github.com/ffind-dev/pve-ups")
    # What is left are examples inside placeholders and texts, never something that is loaded.
    loaded = {u for src in SOURCES.values() for u in re.findall(r'(?:src|href|fetch\()="?(https?://[^\s"]+)', src)}
    assert all(u.startswith(allowed) for u in loaded), loaded
    assert not [u for u in foreign if re.search(r"googleapis|gstatic|jsdelivr|unpkg|cdn", u)]


def test_the_manuals_bring_everything_along():
    # They also have to work from a folder, without the appliance.
    for name in MANUALS:
        src = (WEB / name).read_text("utf-8")
        assert not re.findall(r'<(?:script|img|iframe)[^>]+src="', src), name
        assert not re.findall(r'<link[^>]+rel="stylesheet"', src), name


def test_the_online_manual_has_every_file_it_needs():
    # .github/workflows/pages.yml publishes a handful of files, not the repository.
    github = WEB.parents[1] / ".github"
    copied = re.search(r"cp -r (.+?) _site/", (github / "workflows/pages.yml").read_text("utf-8"), re.S)
    files = [WEB.parents[1] / f for f in copied[1].replace("\\", " ").split()]
    assert all(f.exists() for f in files)
    names = {f.name for f in files}
    for page in (f for f in files if f.suffix == ".html"):
        src = page.read_text("utf-8")
        local = re.findall(r"""(?:href="|src="|url\("?)(?!https?:|data:|#|/")([^"#)]+)""", src)
        assert local and {p.split("/")[0] for p in local} <= names, page.name


def test_every_text_is_used():
    """A text nobody shows is still translated twice and read by whoever looks for one."""
    everything = "\n".join(SOURCES.values())
    # Keys put together at run time: t("prefix." + name), `prefix.${name}`.
    built = set(re.findall(r'["`]([a-z][A-Za-z0-9_.]*[._])(?:"\s*\+|\$\{)', everything))
    unused = [k for k in DICTS["en"] if f'"{k}"' not in everything and f"'{k}'" not in everything
              and not any(k.startswith(p) for p in built)]
    # Named by the hint of their field, see setHints().
    unused = [k for k in unused if not k.startswith(("hint.", "err."))]
    assert not unused


def test_texts_stay_short():
    longest = {"btn.": 34, "nav.": 26, "lbl.": 55, "hint.": 140, "tip.": 200, "err.": 200}
    for lang, texts in DICTS.items():
        for prefix, limit in longest.items():
            too_long = {k: len(v) for k, v in texts.items() if k.startswith(prefix) and len(v) > limit}
            assert not too_long, (lang, too_long)
