"""Single source of truth for Barotrauma rectangle Y semantics.

The game/editor convention used by this project is:
  rect.y is the TOP edge
  a rectangle occupies [x, y-height, x+width, y]
  centre = (x + width/2, y - height/2)

Do not write ad-hoc y/height bounds anywhere else.
"""

from __future__ import annotations


def rect_bounds(rect: dict) -> tuple[float, float, float, float]:
    """Return (left, bottom, right, top) for a top-anchored game rect."""
    x = float(rect["x"])
    y = float(rect["y"])
    width = float(rect["width"])
    height = float(rect["height"])
    return (x, y - height, x + width, y)


def rect_center(rect: dict) -> tuple[float, float]:
    left, bottom, right, top = rect_bounds(rect)
    return ((left + right) / 2.0, (bottom + top) / 2.0)


def point_in_rect(x: float, y: float, rect: dict) -> bool:
    left, bottom, right, top = rect_bounds(rect)
    return left <= x <= right and bottom <= y <= top


def rects_intersect(first: dict, second: dict) -> bool:
    a_left, a_bottom, a_right, a_top = rect_bounds(first)
    b_left, b_bottom, b_right, b_top = rect_bounds(second)
    return not (
        a_right <= b_left
        or b_right <= a_left
        or a_top <= b_bottom
        or b_top <= a_bottom
    )
