"""Colour palettes for the desktop app."""

from __future__ import annotations

PALETTES: dict[str, dict[str, str]] = {
    "midnight": {
        "bg": "#0b0e13", "panel": "#141922", "panel_alt": "#1b2330",
        "header": "#070a0f", "fg": "#e8edf6", "muted": "#8792a6",
        "ok": "#33d17a", "warn": "#f5a623", "bad": "#ff5c5c",
        "accent": "#4c9aff", "accent_fg": "#07111f",
        "border": "#232c3b", "selection": "#24344f", "field": "#0a0d12",
    },
    "graphite": {
        "bg": "#111113", "panel": "#1a1a1d", "panel_alt": "#232327",
        "header": "#0a0a0c", "fg": "#ededf0", "muted": "#9a9aa4",
        "ok": "#34c759", "warn": "#ff9f0a", "bad": "#ff453a",
        "accent": "#0a84ff", "accent_fg": "#ffffff",
        "border": "#2e2e34", "selection": "#2b3a52", "field": "#0d0d0f",
    },
    "nord": {
        "bg": "#2e3440", "panel": "#3b4252", "panel_alt": "#434c5e",
        "header": "#272c36", "fg": "#eceff4", "muted": "#a9b3c6",
        "ok": "#a3be8c", "warn": "#ebcb8b", "bad": "#bf616a",
        "accent": "#88c0d0", "accent_fg": "#2e3440",
        "border": "#4c566a", "selection": "#4c566a", "field": "#2b303b",
    },
    "daylight": {
        "bg": "#eef1f6", "panel": "#ffffff", "panel_alt": "#e7ecf4",
        "header": "#dfe6f1", "fg": "#141a24", "muted": "#5d6b80",
        "ok": "#17864a", "warn": "#a86400", "bad": "#c62828",
        "accent": "#2563eb", "accent_fg": "#ffffff",
        "border": "#d3dbe7", "selection": "#d5e3ff", "field": "#f7f9fc",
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
