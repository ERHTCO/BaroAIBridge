"""Unit tests for the single Y-axis contract used by Phase 5C rework v2.

Run:
  python tools/test_y_contract.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from compiler.rect_geometry import point_in_rect, rect_bounds, rect_center


def main() -> int:
    hull = {"x": 10, "y": 16, "width": 100, "height": 240}
    assert rect_bounds(hull) == (10.0, -224.0, 110.0, 16.0)
    assert point_in_rect(20, -100, hull) is True
    assert point_in_rect(20, 100, hull) is False
    assert rect_center(hull) == (60.0, -104.0)

    item = {"x": 20, "y": 16, "width": 8, "height": 39}
    assert rect_bounds(item) == (20.0, -23.0, 28.0, 16.0)
    assert rect_center(item) == (24.0, -3.5)

    print("Y contract: PASS")
    print("  hull bounds:", rect_bounds(hull))
    print("  y=-100 in hull:", point_in_rect(20, -100, hull))
    print("  y=100 in hull:", point_in_rect(20, 100, hull))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
