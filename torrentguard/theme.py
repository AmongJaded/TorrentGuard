"""Colour palettes for the desktop app."""

from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "bg": "#0c0f14", "panel": "#121820", "panel_alt": "#19222d",
        "header": "#0a0e13", "fg": "#e6ebf2", "muted": "#8b95a6",
        "ok": "#62d6a4", "warn": "#e5b567", "bad": "#e06c75",
        "accent": "#4fd1c5", "accent_fg": "#06211d",
        "border": "#202a36", "selection": "#173a36", "field": "#0a0e13",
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
        "bg": "#edf0f4", "panel": "#ffffff", "panel_alt": "#e6ebf1",
        "header": "#e2e8ef", "fg": "#171c24", "muted": "#647083",
        "ok": "#247a55", "warn": "#996300", "bad": "#b83b45",
        "accent": "#0f766e", "accent_fg": "#ffffff",
        "border": "#d2dbe4", "selection": "#d6ebe7", "field": "#f7f9fb",
    },
}

DEFAULT_THEME = "midnight"

LABELS = {
    "midnight": "Midnight (dark)",
    "graphite": "Graphite (dark)",
    "nord": "Nord (blue-grey)",
    "daylight": "Daylight (light)",
}


def palette(name: str | None) -> dict[str, str]:
    return PALETTES.get(name or "", PALETTES[DEFAULT_THEME])


def name_of(name: str | None) -> str:
    return name if name in PALETTES else DEFAULT_THEME
