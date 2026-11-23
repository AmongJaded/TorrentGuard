"""Screen-aware window sizing helpers (pure functions, easy to test).

The app used to open at a fixed 1200x820 on a 1280x800 screen, which put the
bottom of the window off-screen and forced the user to stretch it every time.
These helpers fit a desired size to the real screen, remember a usable
geometry, and keep dialogs inside the visible area.
"""

from __future__ import annotations

import re

GEOMETRY_RE = re.compile(r"^(\d+)x(\d+)([+-]-?\d+)([+-]-?\d+)$")


def parse_geometry(value: str) -> tuple[int, int, int, int] | None:
    match = GEOMETRY_RE.match((value or "").strip())
    if not match:
        return None
    width, height, x, y = match.groups()
    return int(width), int(height), int(x), int(y)


def fit_window(desired_width: int, desired_height: int,
               screen_width: int, screen_height: int, *,
               margin_width: int = 48, margin_height: int = 110,
               minimum_width: int = 760,
               minimum_height: int = 560) -> tuple[int, int]:
    """Clamp a desired window size to what the screen can actually show."""
    width = min(desired_width, max(320, screen_width - margin_width))
    height = min(desired_height, max(240, screen_height - margin_height))
    width = max(width, min(minimum_width, max(320, screen_width - margin_width)))
    height = max(height, min(minimum_height,
                             max(240, screen_height - margin_height)))
    return width, height


def center_geometry(width: int, height: int, screen_width: int,
                    screen_height: int, *, y_offset: int = -24) -> str:
    x = max(0, (screen_width - width) // 2)
    y = max(0, (screen_height - height) // 2 + y_offset)
    if x + width > screen_width:
        x = max(0, screen_width - width)
    if y + height > screen_height:
        y = max(0, screen_height - height)
    return f"{width}x{height}+{x}+{y}"


def clamp_geometry(geometry: str, screen_width: int, screen_height: int,
                   *, margin_width: int = 48,
                   margin_height: int = 110) -> str | None:
    """Validate a saved geometry and keep it fully on the current screen."""
    parsed = parse_geometry(geometry)
    if parsed is None:
        return None
    width, height, x, y = parsed
    width, height = fit_window(width, height, screen_width, screen_height,
                               margin_width=margin_width,
                               margin_height=margin_height)
    x = max(0, min(x, screen_width - width))
    y = max(0, min(y, screen_height - height))
    return f"{width}x{height}+{x}+{y}"


def dialog_geometry(parent_width: int, parent_height: int,
                    parent_x: int, parent_y: int,
                    desired_width: int, desired_height: int,
                    screen_width: int, screen_height: int, *,
                    margin_width: int = 64,
                    margin_height: int = 120) -> str:
    """Center a dialog over its parent, clamped to the screen."""
    width = min(desired_width, max(320, screen_width - margin_width))
    height = min(desired_height, max(200, screen_height - margin_height))
    x = parent_x + max(0, (parent_width - width) // 2)
    y = parent_y + max(0, (parent_height - height) // 3)
    x = max(0, min(x, screen_width - width))
    y = max(0, min(y, screen_height - height))
    return f"{width}x{height}+{x}+{y}"
