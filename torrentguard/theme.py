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
}

DEFAULT_THEME = "linen"

LABELS = {
    "midnight": "Midnight (dark)",
    "graphite": "Graphite (dark)",
    "nord": "Nord (blue-grey)",
    "daylight": "Daylight (cool light)",
    "linen": "Linen (warm light)",
}


def palette(name: str | None) -> dict[str, str]:
    return PALETTES.get(name or "", PALETTES[DEFAULT_THEME])


def name_of(name: str | None) -> str:
    return name if name in PALETTES else DEFAULT_THEME
