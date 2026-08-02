from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import Callable

from .model import DrawingSnapshot


ALPHABET = "0123456789abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ!$%&+-.=?^{}"
EMPTY = 72
MAX_RECOMMENDED_DIMENSION = 1000
PRINTER_OPTIMIZATION_LEGACY = "legacy"
PRINTER_OPTIMIZATION_COMPACT = "optimized"
PRINTER_OPTIMIZATION_FULL = "full"
SUPPORTED_PRINTER_OPTIMIZATIONS = (
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_COMPACT,
    PRINTER_OPTIMIZATION_LEGACY,
)
DEFAULT_PRINTER_OPTIMIZATION = PRINTER_OPTIMIZATION_FULL
DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS = True
PRINTER_DESIGN_SMALLER_LAGGIER = "smaller_laggier"
PRINTER_DESIGN_LESS_LAGGY_LARGER = "less_laggy_larger"
SUPPORTED_PRINTER_DESIGNS = (
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
)
DEFAULT_PRINTER_DESIGN = PRINTER_DESIGN_SMALLER_LAGGIER


class GenerationCancelled(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class StoragePileStats:
    pile_number: int
    source_row: int
    left_capacity: int
    right_capacity: int
    total_capacity: int
    left_loaded: int
    right_loaded: int
    total_loaded: int


@dataclass(frozen=True, slots=True)
class PrinterPlan:
    snapshot: DrawingSnapshot
    reset_blocks: int
    printer_design: str
    optimization_mode: str
    merge_empty_structure_gaps: bool
    structure_rows: tuple[int, ...]
    structure_slots: tuple[int, ...]
    route_row_count: int
    logical_period: int
    storage_copies: int
    storage_period: int
    side_capacity: int
    pile_count: int
    pillar_count: int
    decoder_stages: int
    tape_x: int
    bottom_y: int
    output_start_x: int
    sink_x: int
    output_first_y: int
    world_width: int
    world_height: int
    machine_bounds_width: int
    machine_bounds_height: int
    fixed_machine_cells: int
    loaded_storage_blocks: int
    total_machine_cells: int
    first_complete_tick: int
    oversized: bool
    piles: tuple[StoragePileStats, ...]
    fingerprint: str

    @property
    def drawing_width(self) -> int:
        return self.snapshot.width

    @property
    def drawing_height(self) -> int:
        return self.snapshot.height

    @property
    def skipped_structure_count(self) -> int:
        return self.drawing_height - self.pile_count

    @property
    def uses_compact_bottom(self) -> bool:
        return self.optimization_mode != PRINTER_OPTIMIZATION_LEGACY

    @property
    def prunes_empty_structures(self) -> bool:
        return self.optimization_mode == PRINTER_OPTIMIZATION_FULL

    @property
    def compacts_structure_gaps(self) -> bool:
        return (
            self.prunes_empty_structures
            and self.merge_empty_structure_gaps
        )

    @property
    def merged_structure_gap_count(self) -> int:
        if not self.compacts_structure_gaps:
            return 0
        return self.drawing_height - self.route_row_count

    @property
    def saved_alignment_stages(self) -> int:
        if not self.compacts_structure_gaps:
            return 0
        if self.printer_design == PRINTER_DESIGN_LESS_LAGGY_LARGER:
            return 0
        uncompacted = sum(
            self.drawing_height - 1 - row
            for row in self.structure_rows
        )
        return uncompacted - self.decoder_stages

    @property
    def saved_world_columns(self) -> int:
        if self.printer_design == PRINTER_DESIGN_LESS_LAGGY_LARGER:
            if not self.compacts_structure_gaps:
                return 0
            rail_length = self.side_capacity
            uncompacted_bands = (self.drawing_height + 1) // 2
            uncompacted_width = max(
                100,
                uncompacted_bands * (rail_length + 3)
                + 2 * rail_length,
            )
            return uncompacted_width - self.world_width
        return 7 * self.merged_structure_gap_count

    @property
    def saved_world_rows(self) -> int:
        if not self.compacts_structure_gaps:
            return 0
        if self.printer_design == PRINTER_DESIGN_LESS_LAGGY_LARGER:
            return 0
        uncompacted_height = self.side_capacity + 3 * self.drawing_height + 69
        return uncompacted_height - self.world_height


@dataclass(frozen=True, slots=True)
class GeneratedLevel:
    code: str
    sha256: str
    occupied_cells: int
    code_characters: int
    plan_fingerprint: str


def _storage_copies(logical_period: int) -> int:
    if logical_period <= 0:
        raise ValueError("The print period must be positive.")
    copies = 1
    while logical_period * copies < 4 or (logical_period * copies) % 2:
        copies += 1
    return copies


def _phase_slot(
    physical_position: int,
    storage_period: int,
    phase: int,
) -> int:
    # programmed = rotate_left(reverse(physical_bits), phase)
    return (storage_period - 1 - physical_position - phase) % storage_period


def create_plan(
    snapshot: DrawingSnapshot,
    reset_blocks: int,
    *,
    optimization_mode: str = DEFAULT_PRINTER_OPTIMIZATION,
    merge_empty_structure_gaps: bool = DEFAULT_MERGE_EMPTY_STRUCTURE_GAPS,
    printer_design: str = DEFAULT_PRINTER_DESIGN,
) -> PrinterPlan:
    if reset_blocks < 0:
        raise ValueError("Reset blocks cannot be negative.")
    if optimization_mode not in SUPPORTED_PRINTER_OPTIMIZATIONS:
        raise ValueError(
            f"Unsupported printer optimization mode: {optimization_mode}"
        )
    if not isinstance(merge_empty_structure_gaps, bool):
        raise ValueError("Merge empty structure gaps must be on or off.")
    if printer_design not in SUPPORTED_PRINTER_DESIGNS:
        raise ValueError(f"Unsupported printer design: {printer_design}")

    if printer_design == PRINTER_DESIGN_LESS_LAGGY_LARGER:
        return _create_less_laggy_larger_plan(
            snapshot,
            reset_blocks,
            optimization_mode=optimization_mode,
            merge_empty_structure_gaps=merge_empty_structure_gaps,
        )
    return _create_smaller_laggier_plan(
        snapshot,
        reset_blocks,
        optimization_mode=optimization_mode,
        merge_empty_structure_gaps=merge_empty_structure_gaps,
    )


def _create_smaller_laggier_plan(
    snapshot: DrawingSnapshot,
    reset_blocks: int,
    *,
    optimization_mode: str,
    merge_empty_structure_gaps: bool,
) -> PrinterPlan:

    rows = snapshot.height
    logical_period = snapshot.width + reset_blocks
    copies = _storage_copies(logical_period)
    storage_period = logical_period * copies
    side_capacity = storage_period // 2

    row_map = snapshot.row_map()
    if not row_map:
        raise ValueError("A printer plan requires at least one drawn block.")
    if optimization_mode == PRINTER_OPTIMIZATION_FULL:
        structure_rows = tuple(sorted(row_map))
    else:
        structure_rows = tuple(range(rows))
    pile_count = len(structure_rows)
    compact_structure_gaps = (
        optimization_mode == PRINTER_OPTIMIZATION_FULL
        and merge_empty_structure_gaps
    )
    route_row_count = pile_count if compact_structure_gaps else rows
    layout_slots = (
        tuple(range(pile_count))
        if compact_structure_gaps
        else structure_rows
    )
    alignment_stages = tuple(
        route_row_count - 1 - slot for slot in layout_slots
    )

    tape_x = storage_period + 15
    output_first_y = side_capacity + 42
    pile_bottoms = tuple(
        output_first_y
        + rows
        - 1
        - source_row
        + 2 * stages
        for source_row, stages in zip(structure_rows, alignment_stages)
    )
    bottom_y = max(pile_bottoms)
    output_start_x = tape_x + 7 * route_row_count - 2
    sink_x = 2 * storage_period + 7 * route_row_count + 16
    world_width = 2 * storage_period + 7 * route_row_count + 26
    world_height = bottom_y + 30
    machine_bounds_width = storage_period + 7 * route_row_count + 3
    machine_bounds_height = (
        side_capacity + max(pile_bottoms) - min(pile_bottoms) + 3
    )

    pile_stats: list[StoragePileStats] = []
    loaded_storage_blocks = 0
    for pile_number, (row, slot) in enumerate(
        zip(structure_rows, layout_slots),
        start=1,
    ):
        phase = (side_capacity - 1 - 5 * slot) % storage_period
        left_loaded = 0
        right_loaded = 0
        for copy in range(copies):
            copy_offset = copy * logical_period
            for source_x in row_map.get(row, ()):
                slot = _phase_slot(
                    copy_offset + source_x,
                    storage_period,
                    phase,
                )
                if 1 <= slot <= side_capacity:
                    left_loaded += 1
                else:
                    right_loaded += 1
        total_loaded = left_loaded + right_loaded
        loaded_storage_blocks += total_loaded
        pile_stats.append(
            StoragePileStats(
                pile_number=pile_number,
                source_row=row,
                left_capacity=side_capacity,
                right_capacity=side_capacity,
                total_capacity=storage_period,
                left_loaded=left_loaded,
                right_loaded=right_loaded,
                total_loaded=total_loaded,
            )
        )

    decoder_stages = sum(alignment_stages)
    legacy_tail_cells = (
        4 * (rows - 1)
        if optimization_mode == PRINTER_OPTIMIZATION_LEGACY
        else 0
    )
    fixed_machine_cells = (
        10 * pile_count
        + legacy_tail_cells
        + 2 * decoder_stages
        + pile_count
    )
    total_machine_cells = fixed_machine_cells + loaded_storage_blocks
    oversized = (
        world_width > MAX_RECOMMENDED_DIMENSION
        or world_height > MAX_RECOMMENDED_DIMENSION
    )

    fingerprint_payload = {
        "schema": 3,
        "rows": snapshot.rows,
        "width": snapshot.width,
        "height": snapshot.height,
        "reset": reset_blocks,
        "logical_period": logical_period,
        "storage_period": storage_period,
        "optimization_mode": optimization_mode,
        "merge_empty_structure_gaps": merge_empty_structure_gaps,
        "structure_rows": structure_rows,
        "route_row_count": route_row_count,
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    return PrinterPlan(
        snapshot=snapshot,
        reset_blocks=reset_blocks,
        printer_design=PRINTER_DESIGN_SMALLER_LAGGIER,
        optimization_mode=optimization_mode,
        merge_empty_structure_gaps=merge_empty_structure_gaps,
        structure_rows=structure_rows,
        structure_slots=layout_slots,
        route_row_count=route_row_count,
        logical_period=logical_period,
        storage_copies=copies,
        storage_period=storage_period,
        side_capacity=side_capacity,
        pile_count=pile_count,
        pillar_count=pile_count,
        decoder_stages=decoder_stages,
        tape_x=tape_x,
        bottom_y=bottom_y,
        output_start_x=output_start_x,
        sink_x=sink_x,
        output_first_y=output_first_y,
        world_width=world_width,
        world_height=world_height,
        machine_bounds_width=machine_bounds_width,
        machine_bounds_height=machine_bounds_height,
        fixed_machine_cells=fixed_machine_cells,
        loaded_storage_blocks=loaded_storage_blocks,
        total_machine_cells=total_machine_cells,
        first_complete_tick=logical_period + 7 * route_row_count - 6,
        oversized=oversized,
        piles=tuple(pile_stats),
        fingerprint=fingerprint,
    )


def _create_less_laggy_larger_plan(
    snapshot: DrawingSnapshot,
    reset_blocks: int,
    *,
    optimization_mode: str,
    merge_empty_structure_gaps: bool,
) -> PrinterPlan:
    rows = snapshot.height
    logical_period = snapshot.width + reset_blocks

    # The horizontal design has two simultaneously circulating tape legs. One
    # logical copy per leg is enough, except for a one-cell pattern where a
    # second cell is required to keep the loop stable. Legacy intentionally
    # retains the older minimum/even storage sizing rule.
    if optimization_mode == PRINTER_OPTIMIZATION_LEGACY:
        copies = _storage_copies(logical_period)
    else:
        copies = 1 if logical_period >= 2 else 2
    rail_length = logical_period * copies
    storage_period = 2 * rail_length

    row_map = snapshot.row_map()
    if not row_map:
        raise ValueError("A printer plan requires at least one drawn block.")
    if optimization_mode == PRINTER_OPTIMIZATION_FULL:
        structure_rows = tuple(sorted(row_map))
    else:
        structure_rows = tuple(range(rows))
    pile_count = len(structure_rows)
    compact_structure_gaps = (
        optimization_mode == PRINTER_OPTIMIZATION_FULL
        and merge_empty_structure_gaps
    )
    route_row_count = pile_count if compact_structure_gaps else rows

    upper_count = (rows + 1) // 2
    output_rows = tuple(rows - 1 - row for row in structure_rows)
    if compact_structure_gaps:
        top_center_out = sorted(
            (row for row in output_rows if row < upper_count),
            reverse=True,
        )
        bottom_center_out = sorted(
            row for row in output_rows if row >= upper_count
        )
        depth_by_output = {
            row: depth for depth, row in enumerate(top_center_out)
        }
        depth_by_output.update(
            {
                row: depth
                for depth, row in enumerate(bottom_center_out)
            }
        )
        structure_slots = tuple(
            depth_by_output[row] for row in output_rows
        )
        band_count = max(structure_slots) + 1
    else:
        structure_slots = tuple(
            upper_count - 1 - row
            if row < upper_count
            else row - upper_count
            for row in output_rows
        )
        band_count = upper_count

    band_width = rail_length + 3
    machine_bounds_width = band_count * band_width + 2 * rail_length
    machine_bounds_height = rows + 10
    world_width = max(100, machine_bounds_width)
    world_height = max(100, machine_bounds_height)
    x_offset = world_width - machine_bounds_width
    vertical_padding = world_height - machine_bounds_height
    y_offset = (
        vertical_padding // 2 + 1 if vertical_padding else 0
    )

    tape_x = x_offset + 1
    output_first_y = y_offset + 5
    bottom_y = y_offset + machine_bounds_height - 1
    output_start_x = x_offset + band_count * band_width - 1
    sink_x = world_width - 1
    source_xs = tuple(
        tape_x + depth * band_width + rail_length
        for depth in structure_slots
    )
    first_complete_tick = (
        logical_period
        + output_start_x
        - (min(source_xs) + 1)
    )

    pile_stats: list[StoragePileStats] = []
    loaded_storage_blocks = 0
    for pile_number, row in enumerate(structure_rows, start=1):
        loaded_per_side = len(row_map.get(row, ())) * copies
        loaded_storage_blocks += 2 * loaded_per_side
        pile_stats.append(
            StoragePileStats(
                pile_number=pile_number,
                source_row=row,
                left_capacity=rail_length,
                right_capacity=rail_length,
                total_capacity=storage_period,
                left_loaded=loaded_per_side,
                right_loaded=loaded_per_side,
                total_loaded=2 * loaded_per_side,
            )
        )

    fixed_machine_cells = 10 * pile_count
    total_machine_cells = fixed_machine_cells + loaded_storage_blocks
    oversized = (
        world_width > MAX_RECOMMENDED_DIMENSION
        or world_height > MAX_RECOMMENDED_DIMENSION
    )
    fingerprint_payload = {
        "schema": 4,
        "printer_design": PRINTER_DESIGN_LESS_LAGGY_LARGER,
        "rows": snapshot.rows,
        "width": snapshot.width,
        "height": snapshot.height,
        "reset": reset_blocks,
        "logical_period": logical_period,
        "rail_length": rail_length,
        "storage_period": storage_period,
        "optimization_mode": optimization_mode,
        "merge_empty_structure_gaps": merge_empty_structure_gaps,
        "structure_rows": structure_rows,
        "structure_slots": structure_slots,
        "route_row_count": route_row_count,
    }
    fingerprint = hashlib.sha256(
        json.dumps(
            fingerprint_payload,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()

    return PrinterPlan(
        snapshot=snapshot,
        reset_blocks=reset_blocks,
        printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
        optimization_mode=optimization_mode,
        merge_empty_structure_gaps=merge_empty_structure_gaps,
        structure_rows=structure_rows,
        structure_slots=structure_slots,
        route_row_count=route_row_count,
        logical_period=logical_period,
        storage_copies=copies,
        storage_period=storage_period,
        side_capacity=rail_length,
        pile_count=pile_count,
        pillar_count=pile_count,
        decoder_stages=0,
        tape_x=tape_x,
        bottom_y=bottom_y,
        output_start_x=output_start_x,
        sink_x=sink_x,
        output_first_y=output_first_y,
        world_width=world_width,
        world_height=world_height,
        machine_bounds_width=machine_bounds_width,
        machine_bounds_height=machine_bounds_height,
        fixed_machine_cells=fixed_machine_cells,
        loaded_storage_blocks=loaded_storage_blocks,
        total_machine_cells=total_machine_cells,
        first_complete_tick=first_complete_tick,
        oversized=oversized,
        piles=tuple(pile_stats),
        fingerprint=fingerprint,
    )


def encode_base74(value: int) -> str:
    if value < 0:
        raise ValueError("base74 values must be non-negative")
    if value < 74:
        return ALPHABET[value]
    result = ""
    while value:
        result = ALPHABET[value % 74] + result
        value //= 74
    return result


def decode_base74(text: str) -> int:
    value = 0
    for character in text:
        value = value * 74 + ALPHABET.index(character)
    return value


def _encode_run(value: int, count: int, output: list[str]) -> None:
    if count <= 0:
        return
    output.append(ALPHABET[value])
    repeats = count - 1
    if repeats == 0:
        return
    if repeats < 74:
        output.extend(("(0)", ALPHABET[repeats]))
    else:
        output.extend(("(0(", encode_base74(repeats), ")"))


def encode_sparse_v3(
    width: int,
    height: int,
    cells: dict[int, int],
    *,
    cancel_event: threading.Event | None = None,
) -> str:
    if width <= 0 or height <= 0:
        raise ValueError("CMMM world dimensions must be positive.")
    total = width * height
    ordered = sorted(cells.items())
    output: list[str] = []
    cursor = 0
    index = 0
    while index < len(ordered):
        if index % 4096 == 0 and cancel_event is not None:
            if cancel_event.is_set():
                raise GenerationCancelled("Printer generation was cancelled.")
        position, value = ordered[index]
        if not (0 <= position < total):
            raise ValueError(f"cell index {position} is outside the world")
        if value < 0 or value >= 72:
            raise ValueError(f"invalid occupied-cell value: {value}")
        if position < cursor:
            raise ValueError(f"duplicate or unsorted cell index: {position}")
        if position > cursor:
            _encode_run(EMPTY, position - cursor, output)
            cursor = position

        run_value = value
        run_count = 1
        index += 1
        cursor += 1
        while index < len(ordered):
            next_position, next_value = ordered[index]
            if next_position != cursor or next_value != run_value:
                break
            run_count += 1
            cursor += 1
            index += 1
        _encode_run(run_value, run_count, output)

    if cursor < total:
        _encode_run(EMPTY, total - cursor, output)
    return ";".join(
        (
            "V3",
            encode_base74(width),
            encode_base74(height),
            "".join(output),
            "",
            "",
            "0",
        )
    )


def decode_v3(code: str) -> tuple[int, int, list[int]]:
    parts = code.strip().split(";")
    if len(parts) < 4 or parts[0] != "V3":
        raise ValueError("not a CMMM V3 level")
    width = decode_base74(parts[1])
    height = decode_base74(parts[2])
    encoded = parts[3]
    values: list[int] = []
    cursor = 0
    while cursor < len(encoded):
        character = encoded[cursor]
        if character == ")":
            cursor += 2
            distance = ALPHABET.index(encoded[cursor - 1])
            count = ALPHABET.index(encoded[cursor])
        elif character == "(":
            cursor += 1
            start = cursor
            while encoded[cursor] not in "()":
                cursor += 1
            distance = decode_base74(encoded[start:cursor])
            delimiter = encoded[cursor]
            if delimiter == ")":
                cursor += 1
                count = ALPHABET.index(encoded[cursor])
            else:
                cursor += 1
                start = cursor
                while encoded[cursor] != ")":
                    cursor += 1
                count = decode_base74(encoded[start:cursor])
        else:
            values.append(ALPHABET.index(character))
            cursor += 1
            continue
        for _ in range(count):
            values.append(values[len(values) - distance - 1])
        cursor += 1
    if len(values) != width * height:
        raise ValueError(
            f"decoded {len(values)} cells, expected {width * height}"
        )
    return width, height, values


def generate_level(
    plan: PrinterPlan,
    *,
    cancel_event: threading.Event | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> GeneratedLevel:
    if plan.printer_design == PRINTER_DESIGN_LESS_LAGGY_LARGER:
        return _generate_less_laggy_larger_level(
            plan,
            cancel_event=cancel_event,
            progress=progress,
        )
    return _generate_smaller_laggier_level(
        plan,
        cancel_event=cancel_event,
        progress=progress,
    )


def _generate_smaller_laggier_level(
    plan: PrinterPlan,
    *,
    cancel_event: threading.Event | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> GeneratedLevel:
    width = plan.world_width
    height = plan.world_height
    occupied: dict[int, int] = {}
    drawing_rows = plan.drawing_height
    structure_rows = plan.structure_rows
    structure_count = len(structure_rows)
    route_row_count = plan.route_row_count
    storage_period = plan.storage_period
    side_capacity = plan.side_capacity
    row_map = plan.snapshot.row_map()

    def cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("Printer generation was cancelled.")

    def report(fraction: float, message: str) -> None:
        if progress is not None:
            progress(max(0.0, min(1.0, fraction)), message)

    def put(x: int, y: int, value: int) -> None:
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(
                f"generated cell ({x}, {y}) is outside {width}x{height}"
            )
        index = y * width + x
        existing = occupied.get(index)
        if existing is not None:
            raise ValueError(
                f"generated-cell collision at ({x}, {y}): "
                f"{existing} versus {value}"
            )
        occupied[index] = value

    report(0.01, "Planning storage piles")
    for pile_index, row in enumerate(structure_rows):
        cancelled()
        slot = pile_index if plan.compacts_structure_gaps else row
        stages = route_row_count - 1 - slot
        left = plan.tape_x + 5 * slot
        right = left + 2
        bottom = (
            plan.output_first_y
            + drawing_rows
            - 1
            - row
            + 2 * stages
        )
        top = bottom - side_capacity

        if (
            plan.optimization_mode == PRINTER_OPTIMIZATION_LEGACY
            and row < drawing_rows - 1
        ):
            put(left - 1, top - 3, 38)
            put(left + 1, top - 3, 36)
            put(left, top - 2, 38)
            put(right, top - 2, 52)
        put(left, top - 1, 16)
        put(right, top - 1, 2)
        put(left + 1, top, 0)
        put(left + 3, top, 2)

        put(left - 1, bottom, 38)
        put(left + 1, bottom, 36)
        put(left + 3, bottom, 0)
        put(left, bottom + 1, 38)
        put(right, bottom + 1, 52)
        put(left + 4, bottom + 1, 2)

        phase = (side_capacity - 1 - 5 * slot) % storage_period
        for copy in range(plan.storage_copies):
            copy_offset = copy * plan.logical_period
            for source_x in row_map.get(row, ()):
                slot = _phase_slot(
                    copy_offset + source_x,
                    storage_period,
                    phase,
                )
                if slot == 0:
                    put(right, top, 24)
                elif slot < side_capacity:
                    put(left, top + slot, 24)
                elif slot == side_capacity:
                    put(left, bottom, 60)
                else:
                    put(right, bottom - (slot - side_capacity), 60)

        if pile_index % 16 == 0 or pile_index == structure_count - 1:
            report(
                0.05 + 0.45 * ((pile_index + 1) / structure_count),
                f"Building storage pile {pile_index + 1:,} "
                f"of {structure_count:,}",
            )

    report(0.52, "Building row-alignment structures")
    decoder_total = max(1, plan.decoder_stages)
    decoder_done = 0
    for pile_index, row in enumerate(structure_rows):
        cancelled()
        slot = pile_index if plan.compacts_structure_gaps else row
        stages = route_row_count - 1 - slot
        pile_left = plan.tape_x + 5 * slot
        pile_bottom = (
            plan.output_first_y
            + drawing_rows
            - 1
            - row
            + 2 * stages
        )
        first_generator_x = pile_left + 5 + 6 * stages
        for stage in range(stages):
            generator_x = first_generator_x + stage
            generator_y = pile_bottom - 1 - 2 * stage
            put(generator_x, generator_y, 18)
            put(generator_x + 1, generator_y + 1, 16)
            decoder_done += 1
        if pile_index % 16 == 0 or pile_index == structure_count - 1:
            report(
                0.52 + 0.28 * (decoder_done / decoder_total),
                f"Aligning output rows {decoder_done:,}/{decoder_total:,}",
            )

    for source_row in structure_rows:
        output_row = drawing_rows - 1 - source_row
        put(plan.sink_x, plan.output_first_y + output_row, 16)

    cancelled()
    if len(occupied) != plan.total_machine_cells:
        raise AssertionError(
            "Generated cell count does not match the printer plan: "
            f"{len(occupied)} versus {plan.total_machine_cells}"
        )

    report(0.84, "Encoding CMMM level code")
    code = encode_sparse_v3(
        width,
        height,
        occupied,
        cancel_event=cancel_event,
    )
    digest = hashlib.sha256(code.encode("utf-8")).hexdigest().upper()
    report(1.0, "Printer code ready")
    return GeneratedLevel(
        code=code,
        sha256=digest,
        occupied_cells=len(occupied),
        code_characters=len(code),
        plan_fingerprint=plan.fingerprint,
    )


def _generate_less_laggy_larger_level(
    plan: PrinterPlan,
    *,
    cancel_event: threading.Event | None = None,
    progress: Callable[[float, str], None] | None = None,
) -> GeneratedLevel:
    width = plan.world_width
    height = plan.world_height
    occupied: dict[int, int] = {}
    drawing_rows = plan.drawing_height
    logical_period = plan.logical_period
    rail_length = plan.side_capacity
    band_width = rail_length + 3
    upper_count = (drawing_rows + 1) // 2
    row_map = plan.snapshot.row_map()
    structure_count = len(plan.structure_rows)
    minimum_source_x = (
        plan.tape_x
        + min(plan.structure_slots) * band_width
        + rail_length
    )

    def cancelled() -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise GenerationCancelled("Printer generation was cancelled.")

    def report(fraction: float, message: str) -> None:
        if progress is not None:
            progress(max(0.0, min(1.0, fraction)), message)

    def put(x: int, y: int, value: int) -> None:
        if not (0 <= x < width and 0 <= y < height):
            raise ValueError(
                f"generated cell ({x}, {y}) is outside {width}x{height}"
            )
        index = y * width + x
        existing = occupied.get(index)
        if existing is not None:
            raise ValueError(
                f"generated-cell collision at ({x}, {y}): "
                f"{existing} versus {value}"
            )
        occupied[index] = value

    report(0.01, "Planning horizontal storage loops")
    for pile_index, (source_row, depth) in enumerate(
        zip(plan.structure_rows, plan.structure_slots, strict=True)
    ):
        cancelled()
        output_row = drawing_rows - 1 - source_row
        output_y = plan.output_first_y + output_row
        base_x = plan.tape_x + depth * band_width
        source_x = base_x + rail_length
        phase = (source_x - minimum_source_x) % logical_period

        if output_row < upper_count:
            fixed_cells = (
                (source_x, output_y - 5, 20),
                (source_x + 1, output_y - 4, 20),
                (base_x - 1, output_y - 4, 34),
                (base_x, output_y - 3, 54),
                (source_x, output_y - 3, 18),
                (base_x - 1, output_y - 2, 2),
                (source_x + 1, output_y - 2, 34),
                (base_x, output_y - 1, 2),
                (source_x, output_y - 1, 54),
            )
            left_y = output_y - 4
            right_y = output_y - 2
        else:
            fixed_cells = (
                (source_x, output_y + 1, 18),
                (base_x, output_y + 1, 20),
                (base_x - 1, output_y + 2, 20),
                (source_x + 1, output_y + 2, 34),
                (base_x, output_y + 3, 18),
                (source_x, output_y + 3, 54),
                (base_x - 1, output_y + 4, 34),
                (source_x + 1, output_y + 4, 20),
                (source_x, output_y + 5, 20),
            )
            right_y = output_y + 2
            left_y = output_y + 4

        for x, y, value in fixed_cells:
            put(x, y, value)

        for drawing_index, drawing_x in enumerate(
            row_map.get(source_row, ())
        ):
            if drawing_index % 4096 == 0:
                cancelled()
            right_slot = (drawing_x - phase) % logical_period
            left_slot = (phase - 1 - drawing_x) % logical_period
            for copy in range(plan.storage_copies):
                offset = copy * logical_period
                put(base_x + left_slot + offset, left_y, 42)
                put(base_x + 1 + right_slot + offset, right_y, 6)

        sink_value = 52 if output_row == drawing_rows - 1 else 16
        put(plan.sink_x, output_y, sink_value)
        if pile_index % 16 == 0 or pile_index == structure_count - 1:
            report(
                0.05 + 0.73 * ((pile_index + 1) / structure_count),
                f"Building horizontal tape {pile_index + 1:,} "
                f"of {structure_count:,}",
            )

    cancelled()
    if len(occupied) != plan.total_machine_cells:
        raise AssertionError(
            "Generated cell count does not match the printer plan: "
            f"{len(occupied)} versus {plan.total_machine_cells}"
        )

    report(0.84, "Encoding CMMM level code")
    code = encode_sparse_v3(
        width,
        height,
        occupied,
        cancel_event=cancel_event,
    )
    digest = hashlib.sha256(code.encode("utf-8")).hexdigest().upper()
    report(1.0, "Printer code ready")
    return GeneratedLevel(
        code=code,
        sha256=digest,
        occupied_cells=len(occupied),
        code_characters=len(code),
        plan_fingerprint=plan.fingerprint,
    )
