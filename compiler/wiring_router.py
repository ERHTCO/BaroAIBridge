"""Cascaded power network + control wiring router.

Power rule enforced here:
  every junctionbox `power` pin carries at most 4 loads + 1 cascade wire (<=5 wires).
  If there are more loads than a single box can feed, extra junction boxes are
  added automatically and chained from the previous box's power pin.

Also routes:
  reactor1.power_out -> junctionbox.power
  navterminal.velocity_x_out -> engine.set_force
  navterminal.velocity_y_out -> ballast pump.set_targetlevel
  periscope.position_out / trigger_out -> coilgun.position_in / trigger_in
  supercapacitor.power_out -> coilgun.power_in
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Iterable

from .blueprint_schema import AutomationSpec, SubBlueprint
from .item_packer import Placement, item_pins

BOX_LOAD_CAPACITY = 4
BOX_MAX_WIRES = 5


class WiringError(ValueError):
    """Raised for missing pins / overloaded wiring plans."""


@dataclass(frozen=True)
class LoadSpec:
    id: str
    prefab: str
    pin: str
    room: str

    def to_dict(self) -> dict:
        return {"id": self.id, "prefab": self.prefab, "pin": self.pin, "room": self.room}


@dataclass(frozen=True)
class JunctionBoxPlan:
    id: str
    room: str
    load_ids: tuple[str, ...]
    incoming_from: str | None
    cascade_to: str | None

    @property
    def load_count(self) -> int:
        return len(self.load_ids)

    @property
    def power_pin_usage(self) -> int:
        # The first box also has a wire from the reactor on its `power` pin.
        # A box's `power` pin physically carries at most 5 wires:
        #   loads + incoming cascade + outgoing cascade + reactor feed
        return (
            self.load_count
            + (1 if self.incoming_from else 0)
            + (1 if self.cascade_to else 0)
            + (1 if self.incoming_from is None else 0)
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "room": self.room,
            "loads": list(self.load_ids),
            "incomingFrom": self.incoming_from,
            "cascadeTo": self.cascade_to,
            "loadCount": self.load_count,
            "powerPinUsage": self.power_pin_usage,
        }


@dataclass(frozen=True)
class PowerPlan:
    loads: tuple[LoadSpec, ...]
    boxes: tuple[JunctionBoxPlan, ...]
    load_to_box: dict[str, str]

    def box(self, box_id: str) -> JunctionBoxPlan:
        for box in self.boxes:
            if box.id == box_id:
                return box
        raise WiringError(f"unknown junction box: {box_id!r}")

    def to_dict(self) -> dict:
        return {
            "loads": [load.to_dict() for load in self.loads],
            "boxes": [box.to_dict() for box in self.boxes],
            "loadToBox": dict(self.load_to_box),
        }


@dataclass(frozen=True)
class WireSpec:
    id: str
    prefab: str
    from_item: str
    from_pin: str
    to_item: str
    to_pin: str
    nodes: tuple[dict, ...]

    def to_payload(self) -> dict:
        return {
            "id": self.id,
            "prefab": self.prefab,
            "from": {"itemId": self.from_item, "connectionName": self.from_pin},
            "to": {"itemId": self.to_item, "connectionName": self.to_pin},
            "nodes": [dict(node) for node in self.nodes],
        }

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "from": f"{self.from_item}.{self.from_pin}",
            "to": f"{self.to_item}.{self.to_pin}",
            "nodes": [dict(node) for node in self.nodes],
        }


@dataclass(frozen=True)
class WireResult:
    wires: tuple[WireSpec, ...]
    pin_usage: dict[str, dict[str, int]]
    junction_boxes: tuple[JunctionBoxPlan, ...]

    def to_dict(self) -> dict:
        return {
            "wireCount": len(self.wires),
            "wires": [wire.to_dict() for wire in self.wires],
            "pinUsage": self.pin_usage,
            "junctionBoxes": [box.to_dict() for box in self.junction_boxes],
        }


@dataclass(frozen=True)
class TurretLink:
    """One turret and the periscope/loader accessories in its room."""

    turret_id: str
    periscope_id: str
    loader_id: str | None
    room: str


@dataclass(frozen=True)
class AutoReactorLink:
    """Two-memory divide/multiply reactor controller components."""

    memory_1: str
    memory_2: str
    divider: str
    multiplier: str


@dataclass(frozen=True)
class RelayGroup:
    """One relay feeding up to four lamps and optionally the next relay."""

    relay_id: str
    room: str
    lamp_ids: tuple[str, ...]
    next_relay_id: str | None = None

    @property
    def wire_count(self) -> int:
        return len(self.lamp_ids) + (1 if self.next_relay_id else 0)


@dataclass(frozen=True)
class RelayPlan:
    groups: tuple[RelayGroup, ...]

    @property
    def first_id(self) -> str:
        return self.groups[0].relay_id

    @property
    def relay_count(self) -> int:
        return len(self.groups)

    def to_dict(self) -> dict:
        return {
            "relayCount": len(self.groups),
            "firstRelay": self.first_id if self.groups else None,
            "groups": [
                {
                    "relay": group.relay_id,
                    "room": group.room,
                    "lamps": list(group.lamp_ids),
                    "next": group.next_relay_id,
                    "powerOutWires": group.wire_count,
                }
                for group in self.groups
            ],
        }


def _pin(catalog: dict, prefab: str, pin_name: str, wanted_kind: str | None = None) -> dict:
    pins = item_pins(catalog, prefab)
    if pin_name not in pins:
        raise WiringError(
            f"pin {prefab}.{pin_name} does not exist; available pins: {sorted(pins) or '(none)'}"
        )
    pin = pins[pin_name]
    if wanted_kind is not None and pin.get("kind") != wanted_kind:
        raise WiringError(
            f"pin {prefab}.{pin_name} is {pin.get('kind')}, expected {wanted_kind}"
        )
    return pin


def plan_power(
    loads: Iterable[LoadSpec],
    room_order: list[str],
    hub_room: str,
    catalog: dict,
    box_rooms: list[str] | None = None,
) -> PowerPlan:
    loads = list(loads)
    if not loads:
        raise WiringError("power plan has no loads")
    for load in loads:
        _pin(catalog, load.prefab, load.pin, "input")
    if hub_room not in room_order:
        raise WiringError(f"hub room {hub_room!r} is not part of the layout")
    if box_rooms:
        invalid = [room for room in box_rooms if room not in room_order]
        if invalid:
            raise WiringError(f"junction-box rooms not in layout: {invalid}")

    count = len(loads)
    if count <= BOX_LOAD_CAPACITY:
        box_count = 1
    else:
        # root: 3 loads + reactor feed + cascade = 5 wires
        # middle boxes: 3 loads + incoming + outgoing = 5 wires
        # last box: 4 loads + incoming = 5 wires
        # capacity(n) = 3*n + 1
        box_count = 2
        while 3 * box_count + 1 < count:
            box_count += 1

    capacities: list[int] = []
    for index in range(box_count):
        if box_count == 1:
            capacities.append(BOX_LOAD_CAPACITY)
        elif index == 0:
            capacities.append(3)
        elif index == box_count - 1:
            capacities.append(BOX_LOAD_CAPACITY)
        else:
            capacities.append(3)
    if sum(capacities) < count:
        raise WiringError(f"internal error: junction box capacity {sum(capacities)} < {count} loads")

    groups: list[list[LoadSpec]] = []
    cursor = 0
    for index in range(box_count):
        take = min(capacities[index], count - cursor)
        if index == box_count - 1:
            take = count - cursor
        if take <= 0:
            raise WiringError("internal error: empty load group")
        group = loads[cursor : cursor + take]
        groups.append(group)
        cursor += take
    if cursor != count:
        raise WiringError("internal error: load partition mismatch")
    for index, group in enumerate(groups):
        if len(group) > capacities[index]:
            raise WiringError(
                f"junction box {index + 1} would carry {len(group)} loads (capacity {capacities[index]})"
            )

    boxes: list[JunctionBoxPlan] = []
    load_to_box: dict[str, str] = {}
    for index, group in enumerate(groups):
        box_id = f"jb_{index + 1}"
        if index == 0:
            room = hub_room
        elif box_rooms:
            room = box_rooms[(index - 1) % len(box_rooms)]
        else:
            room_counts: dict[str, int] = {}
            for load in group:
                room_counts[load.room] = room_counts.get(load.room, 0) + 1
            room = sorted(room_counts.items(), key=lambda item: (-item[1], room_order.index(item[0])))[0][0]
        incoming = f"jb_{index}" if index > 0 else None
        cascade = f"jb_{index + 2}" if index + 1 < box_count else None
        box = JunctionBoxPlan(
            id=box_id,
            room=room,
            load_ids=tuple(load.id for load in group),
            incoming_from=incoming,
            cascade_to=cascade,
        )
        if box.power_pin_usage > BOX_MAX_WIRES:
            raise WiringError(
                f"junction box {box.id} power pin would carry {box.power_pin_usage} wires "
                f"(max {BOX_MAX_WIRES}): loads={box.load_count}, cascades="
                f"{int(box.incoming_from is not None) + int(box.cascade_to is not None)}"
            )
        boxes.append(box)
        for load in group:
            load_to_box[load.id] = box.id

    return PowerPlan(loads=tuple(loads), boxes=tuple(boxes), load_to_box=load_to_box)


def _wire(
    counter: int,
    from_item: str,
    from_pin: str,
    to_item: str,
    to_pin: str,
    placements: dict[str, Placement],
) -> WireSpec:
    if from_item not in placements:
        raise WiringError(f"wire endpoint {from_item!r} has no placement")
    if to_item not in placements:
        raise WiringError(f"wire endpoint {to_item!r} has no placement")
    start = placements[from_item]
    end = placements[to_item]
    return WireSpec(
        id=f"wire_{counter:02d}",
        prefab="wire",
        from_item=from_item,
        from_pin=from_pin,
        to_item=to_item,
        to_pin=to_pin,
        nodes=(
            {"x": round(start.x, 2), "y": round(start.y, 2)},
            {"x": round(end.x, 2), "y": round(end.y, 2)},
        ),
    )


def apply_lamp_defaults(placements: dict[str, Placement]) -> None:
    """Make every generated lamp default to ON after its circuit is powered.

    The Phase 4 C# executor writes `componentProperties`; keeping this default
    in the wiring stage guarantees both compiler-created and caller-supplied
    lamp placements get the same behavior.
    """
    for placement in placements.values():
        if placement.prefab == "lamp":
            placement.component_properties["LightComponent.IsOn"] = True


def route_wires(
    blueprint: SubBlueprint,
    placements: dict[str, Placement],
    power_plan: PowerPlan,
    role_items: dict[str, str],
    catalog: dict,
    turrets: list[TurretLink] | None = None,
    auto_reactor: AutoReactorLink | None = None,
    relay_plan: RelayPlan | None = None,
) -> WireResult:
    """Build all power/control wires and validate every pin + max-wire limit."""
    turrets = turrets or []
    apply_lamp_defaults(placements)
    wires: list[WireSpec] = []
    pin_usage: dict[str, dict[str, int]] = {}

    def add(
        from_item: str,
        from_pin: str,
        to_item: str,
        to_pin: str,
        from_kind: str | None = "output",
        to_kind: str | None = "input",
    ) -> None:
        _pin(catalog, placements[from_item].prefab, from_pin, from_kind)
        _pin(catalog, placements[to_item].prefab, to_pin, to_kind)
        wires.append(_wire(len(wires) + 1, from_item, from_pin, to_item, to_pin, placements))
        pin_usage.setdefault(from_item, {}).setdefault(from_pin, 0)
        pin_usage.setdefault(to_item, {}).setdefault(to_pin, 0)
        pin_usage[from_item][from_pin] += 1
        pin_usage[to_item][to_pin] += 1

    # 1) reactor -> first junction box
    reactor = role_items["reactor"]
    first_box = power_plan.boxes[0]
    # The junctionbox `power` pin is declared as an output, but in Barotrauma it
    # is also the pin that receives the reactor feed and feeds the next box.
    add(reactor, "power_out", first_box.id, "power", to_kind=None)

    # 2) junction-box cascade
    for previous, following in zip(power_plan.boxes, power_plan.boxes[1:]):
        add(previous.id, "power", following.id, "power", to_kind=None)

    # 3) load wires
    for box in power_plan.boxes:
        for load_id in box.load_ids:
            load = next(load for load in power_plan.loads if load.id == load_id)
            add(box.id, "power", load.id, load.pin)

    # 4) turret power + periscope control (one periscope per turret).
    #    coilgunloader has no electrical pin in 1.15.38.1; it is linked to the
    #    turret, not wired.
    supercapacitor = role_items["supercapacitor"]
    for turret in turrets:
        add(supercapacitor, "power_out", turret.turret_id, "power_in")
        add(turret.periscope_id, "position_out", turret.turret_id, "position_in")
        add(turret.periscope_id, "trigger_out", turret.turret_id, "trigger_in")

    # 5) helm -> engine, helm -> ballast pump
    nav = role_items["navterminal"]
    add(nav, "velocity_x_out", role_items["engine"], "set_force")
    add(nav, "velocity_y_out", role_items["pump"], "set_targetlevel")

    # 6) any extra explicit automation entries (custom kind)
    for automation in blueprint.automation:
        if automation.kind != "custom":
            continue
        source_item = role_items.get(str(automation.params.get("source")))
        target_item = role_items.get(str(automation.params.get("target")))
        source_pin = automation.params.get("sourcePin")
        target_pin = automation.params.get("targetPin")
        if not source_item or not target_item or not source_pin or not target_pin:
            raise WiringError(f"automation {automation.id!r}: custom entry needs source/target/sourcePin/targetPin")
        add(str(source_item), str(source_pin), str(target_item), str(target_pin))

    # 7) classic two-memory + divide/multiply auto reactor controller.
    #    The actual 1.15.38.1 reactor pins are `power_value_out` and
    #    `load_value_out` (there is no `max_output_out`), and the junctionbox
    #    exposes `power_value_out` / `load_value_out`. The two memory components
    #    continuously sample grid power and reactor output, divide them into a
    #    utilisation ratio, then multiply back into a target fission rate.
    if auto_reactor is not None:
        reactor_item = role_items["reactor"]
        jb_main = power_plan.boxes[0].id
        add(jb_main, "power_value_out", auto_reactor.memory_1, "signal_in")
        add(reactor_item, "power_value_out", auto_reactor.memory_2, "signal_in")
        add(auto_reactor.memory_1, "signal_out", auto_reactor.divider, "signal_in1")
        add(auto_reactor.memory_2, "signal_out", auto_reactor.divider, "signal_in2")
        add(auto_reactor.divider, "signal_out", auto_reactor.multiplier, "signal_in1")
        add(auto_reactor.memory_2, "signal_out", auto_reactor.multiplier, "signal_in2")
        add(auto_reactor.multiplier, "signal_out", reactor_item, "set_fissionrate")
        add(auto_reactor.divider, "signal_out", reactor_item, "set_turbineoutput")

    # 8) lamp relay cascade: the first relay is a normal load of the power grid,
    #    every relay then feeds up to four lamps and the next relay.
    if relay_plan is not None:
        if not relay_plan.groups:
            raise WiringError("relay plan has no groups")
        for group in relay_plan.groups:
            for lamp_id in group.lamp_ids:
                add(group.relay_id, "power_out", lamp_id, "power")
            if group.next_relay_id is not None:
                add(group.relay_id, "power_out", group.next_relay_id, "power_in")

    # Validate max wires per connection.
    for item_id, pins in pin_usage.items():
        prefab = placements[item_id].prefab
        catalog_pins = item_pins(catalog, prefab)
        for pin_name, used in pins.items():
            maximum = int(catalog_pins[pin_name].get("maxwires", 5))
            if used > maximum:
                raise WiringError(f"{item_id}.{pin_name} uses {used} wires, max {maximum}")

    # Validate junction box power pin usage explicitly (loads + cascades <= 5)
    for box in power_plan.boxes:
        usage = pin_usage.get(box.id, {}).get("power", 0)
        if usage > BOX_MAX_WIRES:
            raise WiringError(f"{box.id}.power carries {usage} wires, max {BOX_MAX_WIRES}")
        if box.load_count > BOX_LOAD_CAPACITY:
            raise WiringError(f"{box.id} feeds {box.load_count} loads, max {BOX_LOAD_CAPACITY}")

    return WireResult(wires=tuple(wires), pin_usage=pin_usage, junction_boxes=power_plan.boxes)
