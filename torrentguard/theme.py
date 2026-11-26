"""Colour palettes for the desktop app."""

from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "bg": "#0b100e", "panel": "#121915", "panel_alt": "#18231e",
        "header": "#090d0b", "fg": "#edf2ed", "muted": "#8e9c95",
        "ok": "#79d6a3", "warn": "#e3b873", "bad": "#e17a83",
        "accent": "#5be0bd", "accent_fg": "#05211a",
        "border": "#223029", "selection": "#143a31", "field": "#090d0b",
    },
    "graphite": {
        "bg": "#111214", "panel": "#191b1e", "panel_alt": "#22252a",
        "header": "#0b0c0e", "fg": "#eceef1", "muted": "#989da6",
        "ok": "#63d39d", "warn": "#e5b567", "bad": "#dd6b73",
        "accent": "#5ad3c5", "accent_fg": "#06211f",
        "border": "#2b2f35", "selection": "#1d3835", "field": "#0d0e10",
    },
    "nord": {
        "bg": "#2b313c", "panel": "#353c49", "panel_alt": "#414957",
        "header": "#252a33", "fg": "#edf0f5", "muted": "#aab4c4",
        "ok": "#a8c69b", "warn": "#e6c98b", "bad": "#c47a80",
        "accent": "#9fc7c4", "accent_fg": "#28302f",
        "border": "#4a5568", "selection": "#3d5955", "field": "#282e38",
    },
    "daylight": {
        "bg": "#f1f5f2", "panel": "#ffffff", "panel_alt": "#e8efea",
        "header": "#e5ece7", "fg": "#16211b", "muted": "#62726a",
        "ok": "#247b57", "warn": "#946300", "bad": "#b33b48",
        "accent": "#0f766e", "accent_fg": "#ffffff",
        "border": "#d3ded7", "selection": "#d6efe7", "field": "#f8fbf9",
    },
    "linen": {
        "bg": "#f2eee5", "panel": "#fbf9f3", "panel_alt": "#e9e3d6",
        "header": "#ebe5d8", "fg": "#1d251f", "muted": "#6d7469",
        "ok": "#2d7954", "warn": "#9a6418", "bad": "#b3454e",
        "accent": "#1f6f5a", "accent_fg": "#fbf9f3",
        "border": "#d8d0c1", "selection": "#dce8de", "field": "#fffdf7",
    },
    "sakura": {
        "bg": "#fbf4f2", "panel": "#fffbfa", "panel_alt": "#f6e7e4",
        "header": "#f3e1df", "fg": "#2a2022", "muted": "#7b6c6e",
        "ok": "#2f7d5e", "warn": "#a46932", "bad": "#b4455a",
        "accent": "#b64b6a", "accent_fg": "#fffaf9",
        "border": "#e8d1d1", "selection": "#f4dfe4", "field": "#fffdfc",
    },
    "moonlit": {
        "bg": "#0d1220", "panel": "#151b2b", "panel_alt": "#1d2538",
        "header": "#0a0f1a", "fg": "#edf1fa", "muted": "#9aa6bd",
        "ok": "#6fd3b0", "warn": "#e0b77b", "bad": "#e08397",
        "accent": "#a78bfa", "accent_fg": "#170f2e",
        "border": "#263149", "selection": "#2d2549", "field": "#0b101a",
    },
    "matcha": {
        "bg": "#f2f5ea", "panel": "#fbfcf7", "panel_alt": "#e6eddb",
        "header": "#e8efe0", "fg": "#232a20", "muted": "#6c7566",
        "ok": "#2f7d56", "warn": "#9b6b24", "bad": "#b04c54",
        "accent": "#4a7c59", "accent_fg": "#ffffff",
        "border": "#d5dfcc", "selection": "#dfead9", "field": "#fcfdf9",
    },
}

# Portrait art used only by the anime themes.  The GUI loads these relative to
# assets/; they are optional, so a missing file simply falls back to the flat
# header.
THEME_BG = {
    "sakura": "themes/sakura-source.png",
    "moonlit": "themes/moonlit-source.png",
}

THEME_ART = {
    "sakura": "themes/sakura.png",
    "moonlit": "themes/moonlit.png",
    "matcha": "themes/matcha.png",
}

# Full-body background art, used as a right-side character rail on wide windows.
THEME_FULL = {
    "sakura": "themes/sakura-full.png",
    "moonlit": "themes/moonlit-full.png",
    "matcha": "themes/matcha-full.png",
}

# Edge-to-edge left skin, 420x740.
THEME_SKIN = {
    "sakura": "themes/sakura-skin.png",
    "moonlit": "themes/moonlit-skin.png",
    "matcha": "themes/matcha-skin.png",
}

DEFAULT_THEME = "linen"

LABELS = {
    "midnight": "Midnight (dark)",
    "graphite": "Graphite (dark)",
    "nord": "Nord (blue-grey)",
    "daylight": "Daylight (cool light)",
    "linen": "Linen (warm light)",
    "sakura": "Sakura (anime light)",
    "moonlit": "Moonlit (anime dark)",
    "matcha": "Matcha (anime light)",
}


def palette(name: str | None) -> dict[str, str]:
    return PALETTES.get(name or "", PALETTES[DEFAULT_THEME])


def name_of(name: str | None) -> str:
    return name if name in PALETTES else DEFAULT_THEME
