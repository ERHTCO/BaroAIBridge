"""BaroAIBridge Phase 2B deterministic submarine compiler package."""

from .blueprint_schema import (
    AutomationSpec,
    BlueprintError,
    ConnectionSpec,
    Meta,
    RoomSpec,
    SubBlueprint,
    TurretSpec,
)
from .compiler import CompileError, CompiledSub, compile_blueprint
from .hull_sealer import SealError, seal_hulls
from .item_packer import DeviceSpec, PackError, Placement, pack_devices
from .layout_solver import GRID_H, GRID_W, Layout, LayoutError, solve_layout
from .waypoint_builder import WaypointError, WaypointPlan, build_waypoints
from .wiring_router import WiringError, plan_power, route_wires

__all__ = [
    "AutomationSpec",
    "BlueprintError",
    "CompileError",
    "CompiledSub",
    "ConnectionSpec",
    "DeviceSpec",
    "GRID_H",
    "GRID_W",
    "Layout",
    "LayoutError",
    "Meta",
    "PackError",
    "Placement",
    "RoomSpec",
    "SealError",
    "SubBlueprint",
    "TurretSpec",
    "WaypointError",
    "WaypointPlan",
    "WiringError",
    "build_waypoints",
    "compile_blueprint",
    "pack_devices",
    "plan_power",
    "route_wires",
    "seal_hulls",
    "solve_layout",
]
