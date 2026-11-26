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
    "rose": {
        "bg": "#fbf4f2", "panel": "#fffbfa", "panel_alt": "#f6e7e4",
        "header": "#f3e1df", "fg": "#2a2022", "muted": "#7b6c6e",
        "ok": "#2f7d5e", "warn": "#a46932", "bad": "#b4455a",
        "accent": "#b64b6a", "accent_fg": "#fffaf9",
        "border": "#e8d1d1", "selection": "#f4dfe4", "field": "#fffdfc",
    },
    "indigo": {
        "bg": "#0d1220", "panel": "#151b2b", "panel_alt": "#1d2538",
        "header": "#0a0f1a", "fg": "#edf1fa", "muted": "#9aa6bd",
        "ok": "#6fd3b0", "warn": "#e0b77b", "bad": "#e08397",
        "accent": "#a78bfa", "accent_fg": "#170f2e",
        "border": "#263149", "selection": "#2d2549", "field": "#0b101a",
    },
    "sage": {
        "bg": "#f2f5ea", "panel": "#fbfcf7", "panel_alt": "#e6eddb",
        "header": "#e8efe0", "fg": "#232a20", "muted": "#6c7566",
        "ok": "#2f7d56", "warn": "#9b6b24", "bad": "#b04c54",
        "accent": "#4a7c59", "accent_fg": "#ffffff",
        "border": "#d5dfcc", "selection": "#dfead9", "field": "#fcfdf9",
    },
    "ember": {
        "bg": "#171110", "panel": "#211815", "panel_alt": "#2c1f1a",
        "header": "#120d0c", "fg": "#f6ece5", "muted": "#b09a8d",
        "ok": "#7fc89b", "warn": "#e5a15e", "bad": "#e07878",
        "accent": "#e0864f", "accent_fg": "#25120a",
        "border": "#3a2a23", "selection": "#3b261d", "field": "#120d0c",
    },
    "plum": {
        "bg": "#140f18", "panel": "#1d1622", "panel_alt": "#281d31",
        "header": "#100b13", "fg": "#f3eaf6", "muted": "#a99aae",
        "ok": "#86cfa9", "warn": "#dcb273", "bad": "#dd7e8d",
        "accent": "#c084d8", "accent_fg": "#1c1024",
        "border": "#35293e", "selection": "#34223f", "field": "#100b13",
    },
    "ocean": {
        "bg": "#07141a", "panel": "#0d1e26", "panel_alt": "#132a33",
        "header": "#061015", "fg": "#e8f3f6", "muted": "#8fa8b0",
        "ok": "#65c9a2", "warn": "#e0b36b", "bad": "#df7b89",
        "accent": "#3fb6cf", "accent_fg": "#041a20",
        "border": "#1c3742", "selection": "#123a43", "field": "#061015",
    },
    "sand": {
        "bg": "#f2eadc", "panel": "#fbf6ec", "panel_alt": "#e9ddca",
        "header": "#eee3d1", "fg": "#2a241b", "muted": "#746a5b",
        "ok": "#3c7d59", "warn": "#9a6a24", "bad": "#b64a4a",
        "accent": "#9c6b39", "accent_fg": "#fffaf1",
        "border": "#d9c9b2", "selection": "#eadac3", "field": "#fffdf7",
    },
    "porcelain": {
        "bg": "#eef2f6", "panel": "#ffffff", "panel_alt": "#e1e8ef",
        "header": "#e8eef4", "fg": "#16212b", "muted": "#617180",
        "ok": "#2d7f63", "warn": "#9a691f", "bad": "#b53f4e",
        "accent": "#2f6fba", "accent_fg": "#ffffff",
        "border": "#ccd8e3", "selection": "#dce8f4", "field": "#f9fbfd",
    },
    "neon": {
        "bg": "#09071a", "panel": "#15102e", "panel_alt": "#211642",
        "header": "#070512", "fg": "#ffffff", "muted": "#c3b8ea",
        "ok": "#42ffb0", "warn": "#ffd166", "bad": "#ff5d73",
        "accent": "#ff3df2", "accent_fg": "#180015",
        "border": "#3b2c6b", "selection": "#3a1a4d", "field": "#0d0a20",
    },
    "cyber": {
        "bg": "#031014", "panel": "#081f26", "panel_alt": "#0c2e36",
        "header": "#020b0e", "fg": "#f1fffc", "muted": "#9dd4cf",
        "ok": "#9bff6a", "warn": "#ffe45e", "bad": "#ff4d6d",
        "accent": "#00f5d4", "accent_fg": "#001a17",
        "border": "#155e63", "selection": "#0a3f45", "field": "#03161b",
    },
    "ultraviolet": {
        "bg": "#0f0624", "panel": "#1a0d3a", "panel_alt": "#25104f",
        "header": "#0a041a", "fg": "#f7f0ff", "muted": "#c0aee0",
        "ok": "#00f5d4", "warn": "#ffbe0b", "bad": "#ff006e",
        "accent": "#b026ff", "accent_fg": "#160020",
        "border": "#3c1a6a", "selection": "#2a0f52", "field": "#100626",
    },
    "acid": {
        "bg": "#0a0f04", "panel": "#111a08", "panel_alt": "#1a260c",
        "header": "#070b02", "fg": "#f6ffe8", "muted": "#b3c98f",
        "ok": "#7dffb2", "warn": "#ffd60a", "bad": "#ff4d6d",
        "accent": "#c6ff00", "accent_fg": "#101700",
        "border": "#2c3d12", "selection": "#20300b", "field": "#0b1204",
    },
    "solar": {
        "bg": "#fff3d6", "panel": "#fffaf0", "panel_alt": "#ffedc2",
        "header": "#ffedc2", "fg": "#241a07", "muted": "#7a633d",
        "ok": "#15803d", "warn": "#b45309", "bad": "#be123c",
        "accent": "#c2610a", "accent_fg": "#fffaf0",
        "border": "#f0d49a", "selection": "#ffe6a8", "field": "#fffdf7",
    },
    "candy": {
        "bg": "#fff7fb", "panel": "#ffffff", "panel_alt": "#ffe6f2",
        "header": "#ffe6f2", "fg": "#2b1024", "muted": "#8a5c74",
        "ok": "#00796b", "warn": "#c2410c", "bad": "#d90429",
        "accent": "#c2186b", "accent_fg": "#ffffff",
        "border": "#ffc2dd", "selection": "#ffd9ea", "field": "#fffafd",
    },
    "cobalt": {
        "bg": "#eef6ff", "panel": "#ffffff", "panel_alt": "#dceeff",
        "header": "#dceeff", "fg": "#0b2033", "muted": "#56708a",
        "ok": "#047857", "warn": "#b45309", "bad": "#dc2626",
        "accent": "#0b63f6", "accent_fg": "#ffffff",
        "border": "#bdd7f0", "selection": "#d8e9ff", "field": "#fbfdff",
    },
}

DEFAULT_THEME = "linen"

LABELS = {
    "midnight": "Midnight (dark)",
    "graphite": "Graphite (dark)",
    "nord": "Nord (blue-grey)",
    "daylight": "Daylight (cool light)",
    "linen": "Linen (warm light)",
    "rose": "Rose (light)",
    "indigo": "Indigo (dark)",
    "sage": "Sage (light)",
    "ember": "Ember (warm dark)",
    "plum": "Plum (dark)",
    "ocean": "Ocean (dark)",
    "sand": "Sand (warm light)",
    "porcelain": "Porcelain (light)",
    "neon": "Neon (vivid dark)",
    "cyber": "Cyber (vivid dark)",
    "ultraviolet": "Ultraviolet (vivid dark)",
    "acid": "Acid (vivid dark)",
    "solar": "Solar (vivid light)",
    "candy": "Candy (vivid light)",
    "cobalt": "Cobalt (vivid light)",
}


def palette(name: str | None) -> dict[str, str]:
    return PALETTES.get(name or "", PALETTES[DEFAULT_THEME])


def name_of(name: str | None) -> str:
    return name if name in PALETTES else DEFAULT_THEME
