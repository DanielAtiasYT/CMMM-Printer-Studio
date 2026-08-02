from __future__ import annotations

import math
import threading
from dataclasses import dataclass
from types import MappingProxyType
from typing import Callable, Iterable, Mapping

from .model import Bounds
from .printer import (
    ALPHABET,
    EMPTY,
    GeneratedLevel,
    GenerationCancelled,
    PrinterPlan,
    decode_base74,
    generate_level,
)


OFFSETS = ((1, 0), (0, -1), (-1, 0), (0, 1))
UPDATE_DIRECTIONS = (0, 2, 3, 1)
CELL_TYPE_NAMES = (
    "generator",
    "rotator_clockwise",
    "rotator_counterclockwise",
    "mover",
    "slider",
    "push",
    "wall",
    "enemy",
    "trash",
)
_ALPHABET_INDEX = {character: value for value, character in enumerate(ALPHABET)}

# Exact profiling clones every live cell and then visits the machine once per
# requested tick.  Above this product the structural fallback avoids a large
# second simulation while still showing where active mechanics are concentrated.
MAX_EXACT_LAG_CELL_TICKS = 1_250_000


class PreviewCancelled(RuntimeError):
    """Raised when preview construction or multi-tick stepping is cancelled."""


@dataclass(frozen=True, slots=True)
class PreviewCell:
    """One immutable, render-ready CMMM cell at a machine tick.

    ``cell_id`` remains stable while a cell moves or rotates. A generator clone
    receives a new ID, and a cell consumed by trash simply disappears from the
    next frame. That lets the UI interpolate positions without guessing which
    block in one frame corresponds to which block in the next.
    """

    cell_id: int
    cell_type: int
    direction: int
    x: int
    y: int

    @property
    def kind(self) -> str:
        if 0 <= self.cell_type < len(CELL_TYPE_NAMES):
            return CELL_TYPE_NAMES[self.cell_type]
        return f"cell_{self.cell_type}"

    @property
    def value(self) -> int:
        """Return the canonical even CMMM V3 value for this cell."""

        return self.direction * 18 + self.cell_type * 2

    @property
    def is_mover(self) -> bool:
        return self.cell_type == 3


@dataclass(frozen=True, slots=True)
class PreviewOverviewBucket:
    """Compact summary of occupied cells in one square world region.

    Buckets are anchored to the world origin, so their positions stay stable
    while the viewport pans. ``min_x`` and ``min_y`` identify the inclusive
    top-left world coordinate; ``size`` is both the bucket width and height in
    cells.
    """

    min_x: int
    min_y: int
    size: int
    cell_count: int
    mover_count: int


@dataclass(frozen=True, slots=True)
class PreviewFrame:
    """Immutable snapshot suitable for drawing or comparing with another frame."""

    tick: int
    world_width: int
    world_height: int
    playing: bool
    cells: tuple[PreviewCell, ...]
    live_cell_count: int
    mover_count: int
    overview_buckets: tuple[PreviewOverviewBucket, ...] = ()


@dataclass(frozen=True, slots=True)
class LagHeatPoint:
    """Predicted simulator workload in one square world region.

    ``x`` and ``y`` are the top-left world coordinate of the region.  The
    region's side length is :attr:`LagHeatmap.bucket_size`.  ``activity`` is a
    compatibility name for the additive, weighted :attr:`workload` score.  It
    is *not* a frame-rate measurement.  The raw counters remain available so a
    UI can explain why a region is hot rather than presenting false precision.
    ``peak_tick_workload`` captures the region's worst single sampled tick;
    cumulative ``activity`` remains useful for sustained pressure.
    """

    x: int
    y: int
    activity: int
    generator_updates: int = 0
    rotator_updates: int = 0
    mover_updates: int = 0
    push_visits: int = 0
    spawns: int = 0
    deletes: int = 0
    moves: int = 0
    peak_tick_workload: int = 0
    sample_ticks: int = 1

    @property
    def workload(self) -> int:
        """Return additive predicted-work units for spatial aggregation."""

        return self.activity

    @property
    def weighted_score(self) -> int:
        """Explicit alias for :attr:`workload` for diagnostic consumers."""

        return self.activity

    @property
    def average_tick_workload(self) -> float:
        """Return mean predicted work per sampled tick in this region."""

        return self.activity / max(1, self.sample_ticks)

    @property
    def average_workload_per_tick(self) -> float:
        """Readable alias for :attr:`average_tick_workload`."""

        return self.average_tick_workload

    @property
    def total_events(self) -> int:
        """Return the unweighted number of recorded simulator events."""

        return sum(self._counter_values)

    @property
    def grid_mutations(self) -> int:
        """Return cell creations, deletions, and movements in this region."""

        return self.spawns + self.deletes + self.moves

    @property
    def workload_breakdown(self) -> tuple[tuple[str, int], ...]:
        """Return weighted work by cause in stable display order."""

        return _lag_workload_breakdown(self._counter_values)

    @property
    def dominant_cause(self) -> str:
        """Return the cause contributing the most weighted work."""

        return _dominant_lag_cause(self.workload_breakdown)

    @property
    def _counter_values(self) -> tuple[int, ...]:
        return (
            self.generator_updates,
            self.rotator_updates,
            self.mover_updates,
            self.push_visits,
            self.spawns,
            self.deletes,
            self.moves,
        )


@dataclass(frozen=True, slots=True)
class LagHeatmap:
    """Immutable, deterministic activity profile for a simulated tick range.

    This is a predicted-work estimate rather than a measurement of frame rate
    in CMMM.  ``reference_activity`` is the nearest-rank 95th percentile
    of non-empty points; renderers can clamp their hottest colour there so one
    extreme push chain does not make the rest of the machine look inactive.
    ``approximate`` identifies the bounded structural fallback used when an
    exact cloned run would exceed :data:`MAX_EXACT_LAG_CELL_TICKS`.
    ``warmup_ticks`` is the unrecorded lead-in used before the sample.
    ``peak_tick_workload`` is the highest concurrent whole-map work in one
    sampled tick, not the sum of independent regional peaks.
    """

    ticks: int
    bucket_size: int
    points: tuple[LagHeatPoint, ...]
    total_activity: int
    peak_activity: int
    reference_activity: int
    approximate: bool = False
    warmup_ticks: int = 0
    peak_tick_workload: int = 0

    @property
    def workload(self) -> int:
        """Return total additive predicted-work units for the sample."""

        return self.total_activity

    @property
    def weighted_score(self) -> int:
        """Explicit alias for :attr:`workload`."""

        return self.total_activity

    @property
    def average_tick_workload(self) -> float:
        """Return mean predicted work across the whole map per sample tick."""

        return self.total_activity / max(1, self.ticks)

    @property
    def average_workload_per_tick(self) -> float:
        """Readable alias for :attr:`average_tick_workload`."""

        return self.average_tick_workload

    @property
    def total_events(self) -> int:
        """Return the unweighted number of recorded simulator events."""

        return sum(point.total_events for point in self.points)

    @property
    def total_generator_updates(self) -> int:
        return sum(point.generator_updates for point in self.points)

    @property
    def total_rotator_updates(self) -> int:
        return sum(point.rotator_updates for point in self.points)

    @property
    def total_mover_updates(self) -> int:
        return sum(point.mover_updates for point in self.points)

    @property
    def total_push_visits(self) -> int:
        return sum(point.push_visits for point in self.points)

    @property
    def total_spawns(self) -> int:
        return sum(point.spawns for point in self.points)

    @property
    def total_deletes(self) -> int:
        return sum(point.deletes for point in self.points)

    @property
    def total_moves(self) -> int:
        return sum(point.moves for point in self.points)

    @property
    def total_grid_mutations(self) -> int:
        """Return all recorded cell creations, deletions, and movements."""

        return self.total_spawns + self.total_deletes + self.total_moves

    @property
    def workload_breakdown(self) -> tuple[tuple[str, int], ...]:
        """Return total weighted work by cause in stable display order."""

        return _lag_workload_breakdown(
            (
                self.total_generator_updates,
                self.total_rotator_updates,
                self.total_mover_updates,
                self.total_push_visits,
                self.total_spawns,
                self.total_deletes,
                self.total_moves,
            )
        )

    @property
    def dominant_cause(self) -> str:
        """Return the cause contributing the most weighted work."""

        return _dominant_lag_cause(self.workload_breakdown)


@dataclass(slots=True, eq=False)
class _Cell:
    cell_id: int
    cell_type: int
    direction: int
    x: int
    y: int
    last_updated: int = -1
    suppressed: bool = False


@dataclass(frozen=True, slots=True)
class _InitialCell:
    cell_id: int
    cell_type: int
    direction: int
    x: int
    y: int


@dataclass(frozen=True, slots=True)
class _PushParent:
    cell: _Cell
    new_x: int
    new_y: int


_LAG_GENERATOR = 0
_LAG_ROTATOR = 1
_LAG_MOVER = 2
_LAG_PUSH = 3
_LAG_SPAWN = 4
_LAG_DELETE = 5
_LAG_MOVE = 6
_LAG_COUNTER_COUNT = 7

# Relative work in the sparse simulator, deliberately expressed as small
# integer units rather than fake milliseconds.  Generator/mover updates are
# the baseline. Rotators scan four neighbours. A push visit performs several
# rule checks and grid lookups, while mutations update the grid, cell registry,
# type index, and (for movement) coordinates.  The model is meant to rank hot
# regions repeatably; it does not claim to reproduce a particular PC's FPS.
LAG_WORK_WEIGHTS: Mapping[str, int] = MappingProxyType(
    {
        "generator": 1,
        "rotator": 3,
        "mover": 1,
        "push": 5,
        "spawn": 8,
        "delete": 7,
        "move": 6,
    }
)
_LAG_CAUSES = tuple(LAG_WORK_WEIGHTS)
_LAG_WEIGHTS = tuple(LAG_WORK_WEIGHTS.values())


def _lag_workload_breakdown(
    counters: tuple[int, ...],
) -> tuple[tuple[str, int], ...]:
    return tuple(
        (cause, count * weight)
        for cause, count, weight in zip(
            _LAG_CAUSES,
            counters,
            _LAG_WEIGHTS,
            strict=True,
        )
    )


def _dominant_lag_cause(
    breakdown: tuple[tuple[str, int], ...],
) -> str:
    if not breakdown or not any(score for _, score in breakdown):
        return "none"
    # ``max`` keeps the first cause on ties, making the result deterministic.
    return max(breakdown, key=lambda item: item[1])[0]


class _LagActivityRecorder:
    """Bounded spatial counters enabled only for lag profiling."""

    __slots__ = (
        "bucket_size",
        "_counts",
        "_current_tick_workloads",
        "_current_tick_total",
        "_peak_tick_workloads",
        "_peak_tick_total",
    )

    def __init__(self, bucket_size: int) -> None:
        self.bucket_size = bucket_size
        self._counts: dict[tuple[int, int], list[int]] = {}
        self._current_tick_workloads: dict[tuple[int, int], int] = {}
        self._current_tick_total = 0
        self._peak_tick_workloads: dict[tuple[int, int], int] = {}
        self._peak_tick_total = 0

    def record(
        self,
        x: int,
        y: int,
        counter: int,
        amount: int = 1,
    ) -> None:
        size = self.bucket_size
        key = ((x // size) * size, (y // size) * size)
        counts = self._counts.get(key)
        if counts is None:
            counts = [0] * _LAG_COUNTER_COUNT
            self._counts[key] = counts
        counts[counter] += amount
        workload = amount * _LAG_WEIGHTS[counter]
        self._current_tick_workloads[key] = (
            self._current_tick_workloads.get(key, 0) + workload
        )
        self._current_tick_total += workload

    def commit_tick(self) -> None:
        """Commit current work to per-region and whole-map tick peaks."""

        for key, workload in self._current_tick_workloads.items():
            self._peak_tick_workloads[key] = max(
                workload,
                self._peak_tick_workloads.get(key, 0),
            )
        self._peak_tick_total = max(
            self._peak_tick_total,
            self._current_tick_total,
        )
        self._current_tick_workloads.clear()
        self._current_tick_total = 0

    def finish(
        self,
        ticks: int,
        *,
        approximate: bool = False,
        warmup_ticks: int = 0,
    ) -> LagHeatmap:
        # Direct recorder fixtures and future callers remain safe if they
        # finish one exact tick without an explicit commit. Structural counts
        # represent all projected ticks at once and are normalized below.
        if not approximate and self._current_tick_workloads:
            self.commit_tick()

        points = tuple(
            LagHeatPoint(
                x=x,
                y=y,
                activity=sum(
                    count * weight
                    for count, weight in zip(
                        counts,
                        _LAG_WEIGHTS,
                        strict=True,
                    )
                ),
                generator_updates=counts[_LAG_GENERATOR],
                rotator_updates=counts[_LAG_ROTATOR],
                mover_updates=counts[_LAG_MOVER],
                push_visits=counts[_LAG_PUSH],
                spawns=counts[_LAG_SPAWN],
                deletes=counts[_LAG_DELETE],
                moves=counts[_LAG_MOVE],
                peak_tick_workload=(
                    (sum(
                        count * weight
                        for count, weight in zip(
                            counts,
                            _LAG_WEIGHTS,
                            strict=True,
                        )
                    ) + ticks - 1) // ticks
                    if approximate
                    else self._peak_tick_workloads.get((x, y), 0)
                ),
                sample_ticks=ticks,
            )
            for (x, y), counts in sorted(
                self._counts.items(),
                key=lambda item: (item[0][1], item[0][0]),
            )
        )
        activities = sorted(point.activity for point in points)
        total = sum(activities)
        peak = activities[-1] if activities else 0
        if activities:
            reference_index = max(0, math.ceil(len(activities) * 0.95) - 1)
            reference = activities[reference_index]
        else:
            reference = 0
        return LagHeatmap(
            ticks=ticks,
            bucket_size=self.bucket_size,
            points=points,
            total_activity=total,
            peak_activity=peak,
            reference_activity=reference,
            approximate=approximate,
            warmup_ticks=warmup_ticks,
            peak_tick_workload=(
                (total + ticks - 1) // ticks
                if approximate
                else self._peak_tick_total
            ),
        )


ProgressCallback = Callable[[float, str], None]


class PrinterPreviewSimulator:
    """Exact, sparse tick simulator for generated CMMM printer levels.

    The simulator keeps mutable mechanics private and only returns immutable
    frames. Manual :meth:`step` works while paused; :meth:`play` and
    :meth:`pause` are control state for an animation timer owned by the UI.
    Seeking backwards performs a deterministic reset and replay, so entering or
    leaving preview mode never changes the drawing or printer plan.
    """

    def __init__(
        self,
        plan: PrinterPlan,
        *,
        generated_level: GeneratedLevel | None = None,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> None:
        self.plan = plan
        if (
            generated_level is not None
            and generated_level.plan_fingerprint != plan.fingerprint
        ):
            raise ValueError(
                "Generated level does not match this printer plan."
            )
        self.generated_level = generated_level or self._generate(
            cancel_event=cancel_event,
            progress=progress,
        )
        code_parts = self.generated_level.code.strip().split(";")
        if (
            len(code_parts) < 3
            or code_parts[0] != "V3"
            or decode_base74(code_parts[1]) != plan.world_width
            or decode_base74(code_parts[2]) != plan.world_height
        ):
            raise ValueError(
                "Generated level dimensions do not match this printer plan."
            )
        parse_start = 0.0 if generated_level is not None else 0.82
        parse_span = 1.0 - parse_start
        initial = tuple(
            _InitialCell(
                cell_id=index,
                cell_type=(value // 2) % 9,
                direction=value // 18,
                x=position % plan.world_width,
                y=position // plan.world_width,
            )
            for index, (position, value) in enumerate(
                _iter_sparse_generated_cells(
                    self.generated_level.code,
                    cancel_event=cancel_event,
                    progress=(
                        None
                        if progress is None
                        else lambda fraction, message: progress(
                            parse_start + parse_span * fraction,
                            message,
                        )
                    ),
                )
            )
        )
        if len(initial) != self.generated_level.occupied_cells:
            raise AssertionError(
                "Preview cell count does not match generated level: "
                f"{len(initial)} versus "
                f"{self.generated_level.occupied_cells}"
            )
        self._initial_cells = initial
        self._initial_machine_bounds = Bounds(
            min(cell.x for cell in initial),
            min(cell.y for cell in initial),
            max(cell.x for cell in initial),
            max(cell.y for cell in initial),
        )
        self._cells: dict[int, _Cell] = {}
        self._grid: dict[tuple[int, int], _Cell] = {}
        self._type_ids: list[set[int]] = [set() for _ in range(9)]
        self._next_id = len(initial)
        self._tick = 0
        self._playing = False
        self._restore_initial(cancel_event)
        if progress is not None:
            progress(1.0, "Preview ready")

    @classmethod
    def from_plan(
        cls,
        plan: PrinterPlan,
        *,
        generated_level: GeneratedLevel | None = None,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> PrinterPreviewSimulator:
        """Named constructor used by UI code that already has a plan."""

        return cls(
            plan,
            generated_level=generated_level,
            cancel_event=cancel_event,
            progress=progress,
        )

    def clone(
        self,
        *,
        cancel_event: threading.Event | None = None,
    ) -> PrinterPreviewSimulator:
        """Clone the current simulation without regenerating or decoding code."""

        self._cancelled(cancel_event)
        clone = object.__new__(type(self))
        clone.plan = self.plan
        clone.generated_level = self.generated_level
        clone._initial_cells = self._initial_cells
        clone._initial_machine_bounds = self._initial_machine_bounds
        clone._cells = {}
        clone._grid = {}
        clone._type_ids = [set() for _ in range(9)]
        for index, source in enumerate(self._cells.values()):
            if index % 4096 == 0:
                self._cancelled(cancel_event)
            cell = _Cell(
                source.cell_id,
                source.cell_type,
                source.direction,
                source.x,
                source.y,
                source.last_updated,
                source.suppressed,
            )
            clone._cells[cell.cell_id] = cell
            clone._grid[(cell.x, cell.y)] = cell
            clone._type_ids[cell.cell_type].add(cell.cell_id)
        clone._next_id = self._next_id
        clone._tick = self._tick
        clone._playing = self._playing
        return clone

    def analyze_lag(
        self,
        ticks: int,
        *,
        warmup_ticks: int = 0,
        max_buckets: int = 8_000,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> LagHeatmap:
        """Profile update pressure on a clone without changing this simulator.

        The counters cover active generator, rotator, and mover updates; every
        cell visited by push propagation; and each spawn, deletion, and move.
        They deliberately measure deterministic mechanics work rather than
        wall-clock time, which makes profiles repeatable across computers.

        ``warmup_ticks`` advances the clone without recording work before the
        requested sample. This lets callers profile later printer stages while
        preserving the source simulator. Spatial counters are grouped before
        the first tick so even a maximum size world can never allocate more
        than ``max_buckets`` heat points. Large cell-tick workloads use a
        deterministic structural estimate and mark the returned heatmap as
        approximate instead of cloning the entire live machine for every
        requested tick.
        """

        if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks <= 0:
            raise ValueError("Lag analysis ticks must be a positive integer.")
        if (
            not isinstance(warmup_ticks, int)
            or isinstance(warmup_ticks, bool)
            or warmup_ticks < 0
        ):
            raise ValueError(
                "Lag analysis warmup ticks must be a non-negative integer."
            )
        if (
            not isinstance(max_buckets, int)
            or isinstance(max_buckets, bool)
            or max_buckets <= 0
        ):
            raise ValueError(
                "Lag analysis max buckets must be a positive integer."
            )

        self._cancelled(cancel_event)
        if progress is not None:
            progress(0.0, "Preparing lag heatmap")
        bucket_size = self._lag_bucket_size(
            self.plan.world_width,
            self.plan.world_height,
            max_buckets,
        )
        total_ticks = warmup_ticks + ticks
        if len(self._cells) * total_ticks > MAX_EXACT_LAG_CELL_TICKS:
            return self._estimate_lag_structure(
                ticks,
                warmup_ticks=warmup_ticks,
                bucket_size=bucket_size,
                cancel_event=cancel_event,
                progress=progress,
            )

        working = self.clone(cancel_event=cancel_event)
        recorder = _LagActivityRecorder(bucket_size)
        report_every = max(1, total_ticks // 100)
        for offset in range(warmup_ticks):
            self._cancelled(cancel_event)
            working._step_one(cancel_event)
            completed = offset + 1
            if progress is not None and (
                completed == warmup_ticks or completed % report_every == 0
            ):
                progress(
                    completed / total_ticks,
                    f"Warming up lag sample {completed:,} of "
                    f"{warmup_ticks:,} ticks",
                )
        for offset in range(ticks):
            self._cancelled(cancel_event)
            working._step_one(cancel_event, activity=recorder)
            recorder.commit_tick()
            completed = warmup_ticks + offset + 1
            if progress is not None and (
                offset == ticks - 1 or completed % report_every == 0
            ):
                progress(
                    completed / total_ticks,
                    f"Analyzing lag tick {offset + 1:,} of {ticks:,}",
                )
        self._cancelled(cancel_event)
        return recorder.finish(ticks, warmup_ticks=warmup_ticks)

    def _estimate_lag_structure(
        self,
        ticks: int,
        *,
        warmup_ticks: int,
        bucket_size: int,
        cancel_event: threading.Event | None,
        progress: ProgressCallback | None,
    ) -> LagHeatmap:
        """Return a fast, nonmutating estimate from current active mechanics."""

        recorder = _LagActivityRecorder(bucket_size)
        active_types = (0, 1, 2, 3)
        active_count = sum(
            len(self._type_ids[cell_type]) for cell_type in active_types
        )
        pushers = len(self._type_ids[0]) + len(self._type_ids[3])
        # Keep the fallback's extra chain scan bounded independently of world
        # size while retaining more detail when only a few pushers exist.
        push_visit_limit = max(
            2,
            min(64, 2_000_000 // max(1, pushers)),
        )
        processed = 0

        for cell_type in active_types:
            # Counts are commutative and ``finish`` sorts bucket keys, so set
            # iteration stays deterministic while allowing cancellation before
            # any potentially huge intermediate sort on maximum-size printers.
            for cell_id in self._type_ids[cell_type]:
                self._cancelled(cancel_event)
                cell = self._cells.get(cell_id)
                if cell is None:
                    continue

                if cell_type == 0:
                    recorder.record(
                        cell.x,
                        cell.y,
                        _LAG_GENERATOR,
                        ticks,
                    )
                    dx, dy = OFFSETS[cell.direction]
                    source = self._grid.get((cell.x - dx, cell.y - dy))
                    front = self._grid.get((cell.x + dx, cell.y + dy))
                    if source is not None and front is None:
                        recorder.record(
                            cell.x + dx,
                            cell.y + dy,
                            _LAG_SPAWN,
                            ticks,
                        )
                    elif source is not None and front is not None:
                        front_vacated = self._estimate_structural_push(
                            front,
                            cell.direction,
                            1,
                            cell,
                            dont_push=False,
                            recorder=recorder,
                            amount=ticks,
                            visit_limit=push_visit_limit,
                            cancel_event=cancel_event,
                        )
                        if front_vacated:
                            recorder.record(
                                front.x,
                                front.y,
                                _LAG_SPAWN,
                                ticks,
                            )
                elif cell_type in (1, 2):
                    recorder.record(
                        cell.x,
                        cell.y,
                        _LAG_ROTATOR,
                        ticks,
                    )
                else:
                    recorder.record(
                        cell.x,
                        cell.y,
                        _LAG_MOVER,
                        ticks,
                    )
                    self._estimate_structural_push(
                        cell,
                        cell.direction,
                        0,
                        cell,
                        dont_push=True,
                        recorder=recorder,
                        amount=ticks,
                        visit_limit=push_visit_limit,
                        cancel_event=cancel_event,
                    )

                processed += 1
                if processed % 4096 == 0:
                    self._cancelled(cancel_event)
                    if progress is not None:
                        progress(
                            processed / max(1, active_count),
                            "Estimating lag on a large printer",
                        )
                    self._cancelled(cancel_event)

        self._cancelled(cancel_event)
        if progress is not None:
            progress(1.0, "Large-printer lag estimate ready")
        self._cancelled(cancel_event)
        return recorder.finish(
            ticks,
            approximate=True,
            warmup_ticks=warmup_ticks,
        )

    def _estimate_structural_push(
        self,
        cell: _Cell,
        direction: int,
        force: int,
        original: _Cell,
        *,
        dont_push: bool,
        recorder: _LagActivityRecorder,
        amount: int,
        visit_limit: int,
        cancel_event: threading.Event | None,
    ) -> bool:
        """Record one bounded, nonmutating push projection.

        The exact simulator is still authoritative. This helper mirrors its
        straight-line decisions against the current static grid so the large
        fallback can include likely chain traversal and grid mutations without
        cloning or evolving the machine. It returns whether the entry cell is
        projected to vacate its location, which lets generators include a
        likely spawn. No projection can exceed ``visit_limit`` cells.
        """

        parents: list[_PushParent] = []
        entry = cell
        current = cell
        current_force = force
        current_dont_push = dont_push
        visits = 0
        entry_vacated = False

        while True:
            recorder.record(current.x, current.y, _LAG_PUSH, amount)
            visits += 1
            if visits % 64 == 0:
                self._cancelled(cancel_event)
            if visits >= visit_limit:
                return False
            if current.cell_id not in self._cells:
                result = (False, False)
                break
            if current.cell_type == 8:
                result = (
                    (True, True)
                    if current_force > 0
                    else (False, False)
                )
                break
            if current.cell_type == 6:
                result = (False, False)
                break
            if current.cell_type == 4 and direction not in (
                current.direction,
                (current.direction + 2) % 4,
            ):
                result = (False, False)
                break
            if (
                current.cell_type == 0
                and original is current
                and not current_dont_push
            ):
                result = (False, False)
                break

            if current.cell_type == 3:
                if direction == current.direction:
                    current_force += 1
                elif (direction + 2) % 4 == current.direction:
                    current_force -= 1

            dx, dy = OFFSETS[direction]
            new_x, new_y = current.x + dx, current.y + dy
            if not (
                0 <= new_x < self.plan.world_width
                and 0 <= new_y < self.plan.world_height
            ):
                result = (False, False)
                break
            if original is current and not current_dont_push:
                result = (True, False)
                break
            if current_force < 1:
                result = (False, False)
                break

            target = self._grid.get((new_x, new_y))
            if target is None:
                recorder.record(new_x, new_y, _LAG_MOVE, amount)
                entry_vacated = current is entry
                result = (True, False)
                break

            parents.append(_PushParent(current, new_x, new_y))
            current = target
            current_dont_push = False

        while parents:
            parent = parents.pop()
            success, delete_caller = result
            if delete_caller:
                recorder.record(
                    parent.cell.x,
                    parent.cell.y,
                    _LAG_DELETE,
                    amount,
                )
                if parent.cell is entry:
                    entry_vacated = True
                result = (True, False)
            elif success:
                recorder.record(
                    parent.new_x,
                    parent.new_y,
                    _LAG_MOVE,
                    amount,
                )
                if parent.cell is entry:
                    entry_vacated = True
                result = (True, False)
            else:
                result = (False, False)

        return entry_vacated

    @staticmethod
    def _lag_bucket_size(
        world_width: int,
        world_height: int,
        max_buckets: int,
    ) -> int:
        """Return a square bucket size with a hard whole-world point bound."""

        area_per_bucket = (
            world_width * world_height + max_buckets - 1
        ) // max_buckets
        size = max(1, math.isqrt(max(1, area_per_bucket)))
        if size * size < area_per_bucket:
            size += 1
        while (
            (world_width + size - 1) // size
            * ((world_height + size - 1) // size)
            > max_buckets
        ):
            size += 1
        return size

    @property
    def tick(self) -> int:
        return self._tick

    @property
    def is_playing(self) -> bool:
        return self._playing

    @property
    def output_bounds(self) -> Bounds:
        return Bounds(
            self.plan.output_start_x,
            self.plan.output_first_y,
            self.plan.output_start_x + self.plan.logical_period - 1,
            self.plan.output_first_y + self.plan.drawing_height - 1,
        )

    @property
    def drawing_output_bounds(self) -> Bounds:
        """Return the yellow drawing portion of the repeating output window."""

        return Bounds(
            self.plan.output_start_x,
            self.plan.output_first_y,
            self.plan.output_start_x + self.plan.drawing_width - 1,
            self.plan.output_first_y + self.plan.drawing_height - 1,
        )

    @property
    def reset_output_bounds(self) -> Bounds | None:
        """Return the green blank-reset portion, or ``None`` when disabled."""

        if self.plan.reset_blocks <= 0:
            return None
        return Bounds(
            self.plan.output_start_x + self.plan.drawing_width,
            self.plan.output_first_y,
            self.plan.output_start_x + self.plan.logical_period - 1,
            self.plan.output_first_y + self.plan.drawing_height - 1,
        )

    @property
    def initial_machine_bounds(self) -> Bounds:
        return self._initial_machine_bounds

    def play(
        self,
        visible: Bounds | None = None,
        *,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        self._validate_overview_bucket_size(overview_bucket_size)
        self._playing = True
        return self.snapshot(
            visible,
            overview_bucket_size=overview_bucket_size,
        )

    def pause(
        self,
        visible: Bounds | None = None,
        *,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        self._validate_overview_bucket_size(overview_bucket_size)
        self._playing = False
        return self.snapshot(
            visible,
            overview_bucket_size=overview_bucket_size,
        )

    def toggle_play(
        self,
        visible: Bounds | None = None,
        *,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        self._validate_overview_bucket_size(overview_bucket_size)
        self._playing = not self._playing
        return self.snapshot(
            visible,
            overview_bucket_size=overview_bucket_size,
        )

    def reset(
        self,
        *,
        pause: bool = True,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        """Restore tick zero; by default also stop animation playback."""

        self._validate_overview_bucket_size(overview_bucket_size)
        if pause:
            self._playing = False
        self._restore_initial(cancel_event)
        return self.snapshot(
            visible,
            overview_bucket_size=overview_bucket_size,
        )

    def step(
        self,
        ticks: int = 1,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> PreviewFrame:
        """Advance exactly ``ticks`` machine ticks and return the final frame.

        Intermediate immutable frames are intentionally not allocated. This is
        important for seek operations and for large printers; the UI can call
        ``step()`` once per rendered animation frame when it needs every tick.
        """

        if not isinstance(ticks, int) or isinstance(ticks, bool) or ticks < 0:
            raise ValueError("Preview ticks must be a non-negative integer.")
        self._validate_overview_bucket_size(overview_bucket_size)
        if ticks == 0:
            return self.snapshot(
                visible,
                overview_bucket_size=overview_bucket_size,
            )
        for offset in range(ticks):
            self._cancelled(cancel_event)
            self._step_one(cancel_event)
            if progress is not None and (
                offset == ticks - 1 or offset % 16 == 15
            ):
                progress(
                    (offset + 1) / ticks,
                    f"Simulating tick {self._tick:,}",
                )
        return self.snapshot(
            visible,
            overview_bucket_size=overview_bucket_size,
        )

    def step_if_playing(
        self,
        ticks: int = 1,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> PreviewFrame:
        """Advance for an animation timer only when playback is active."""

        if not self._playing:
            return self.snapshot(
                visible,
                overview_bucket_size=overview_bucket_size,
            )
        return self.step(
            ticks,
            visible=visible,
            overview_bucket_size=overview_bucket_size,
            cancel_event=cancel_event,
        )

    def seek(
        self,
        tick: int,
        *,
        visible: Bounds | None = None,
        overview_bucket_size: int | None = None,
        cancel_event: threading.Event | None = None,
        progress: ProgressCallback | None = None,
    ) -> PreviewFrame:
        """Move to an absolute tick, deterministically replaying when needed."""

        if not isinstance(tick, int) or isinstance(tick, bool) or tick < 0:
            raise ValueError("Preview tick must be a non-negative integer.")
        self._validate_overview_bucket_size(overview_bucket_size)
        if tick < self._tick:
            playing = self._playing
            self._restore_initial(cancel_event)
            self._playing = playing
        return self.step(
            tick - self._tick,
            visible=visible,
            overview_bucket_size=overview_bucket_size,
            cancel_event=cancel_event,
            progress=progress,
        )

    def snapshot(
        self,
        visible: Bounds | None = None,
        *,
        overview_bucket_size: int | None = None,
    ) -> PreviewFrame:
        """Return an immutable frame, optionally restricted to a viewport."""

        self._validate_overview_bucket_size(overview_bucket_size)
        if overview_bucket_size is not None:
            cells: tuple[PreviewCell, ...] = ()
            overview_buckets = self._overview_buckets(
                visible,
                overview_bucket_size,
            )
        else:
            if visible is None:
                mutable_cells: Iterable[_Cell] = self._cells.values()
            else:
                mutable_cells = self._visible_cells(visible)
            cells = tuple(
                PreviewCell(
                    cell_id=cell.cell_id,
                    cell_type=cell.cell_type,
                    direction=cell.direction,
                    x=cell.x,
                    y=cell.y,
                )
                for cell in sorted(
                    mutable_cells,
                    key=lambda item: item.cell_id,
                )
            )
            overview_buckets = ()
        return PreviewFrame(
            tick=self._tick,
            world_width=self.plan.world_width,
            world_height=self.plan.world_height,
            playing=self._playing,
            cells=cells,
            live_cell_count=len(self._cells),
            mover_count=len(self._type_ids[3]),
            overview_buckets=overview_buckets,
        )

    def output_rows(self) -> tuple[str, ...]:
        """Return the currently printed output window as top-to-bottom bits."""

        bounds = self.output_bounds
        return tuple(
            "".join(
                "1"
                if (
                    (cell := self._grid.get((x, y))) is not None
                    and cell.cell_type == 3
                )
                else "0"
                for x in range(bounds.min_x, bounds.max_x + 1)
            )
            for y in range(bounds.min_y, bounds.max_y + 1)
        )

    def _generate(
        self,
        *,
        cancel_event: threading.Event | None,
        progress: ProgressCallback | None,
    ) -> GeneratedLevel:
        def report(fraction: float, message: str) -> None:
            if progress is not None:
                progress(0.82 * fraction, message)

        try:
            return generate_level(
                self.plan,
                cancel_event=cancel_event,
                progress=report if progress is not None else None,
            )
        except GenerationCancelled as error:
            raise PreviewCancelled(str(error)) from error

    def _restore_initial(
        self,
        cancel_event: threading.Event | None = None,
    ) -> None:
        self._cells.clear()
        self._grid.clear()
        for ids in self._type_ids:
            ids.clear()
        for index, initial in enumerate(self._initial_cells):
            if index % 4096 == 0:
                self._cancelled(cancel_event)
            cell = _Cell(
                initial.cell_id,
                initial.cell_type,
                initial.direction,
                initial.x,
                initial.y,
            )
            self._cells[cell.cell_id] = cell
            self._grid[(cell.x, cell.y)] = cell
            self._type_ids[cell.cell_type].add(cell.cell_id)
        self._next_id = len(self._initial_cells)
        self._tick = 0

    def _visible_cells(self, visible: Bounds) -> Iterable[_Cell]:
        min_x = max(0, visible.min_x)
        min_y = max(0, visible.min_y)
        max_x = min(self.plan.world_width - 1, visible.max_x)
        max_y = min(self.plan.world_height - 1, visible.max_y)
        if min_x > max_x or min_y > max_y:
            return ()
        area = (max_x - min_x + 1) * (max_y - min_y + 1)
        if area <= len(self._cells) * 2:
            return tuple(
                cell
                for y in range(min_y, max_y + 1)
                for x in range(min_x, max_x + 1)
                if (cell := self._grid.get((x, y))) is not None
            )
        return tuple(
            cell
            for cell in self._cells.values()
            if min_x <= cell.x <= max_x and min_y <= cell.y <= max_y
        )

    def _overview_buckets(
        self,
        visible: Bounds | None,
        bucket_size: int,
    ) -> tuple[PreviewOverviewBucket, ...]:
        """Aggregate occupied cells without allocating render-ready cells."""

        counts: dict[tuple[int, int], list[int]] = {}
        for cell in self._cells.values():
            if visible is not None and not visible.contains(cell.x, cell.y):
                continue
            key = (cell.x // bucket_size, cell.y // bucket_size)
            bucket_counts = counts.get(key)
            if bucket_counts is None:
                bucket_counts = [0, 0]
                counts[key] = bucket_counts
            bucket_counts[0] += 1
            if cell.cell_type == 3:
                bucket_counts[1] += 1

        return tuple(
            PreviewOverviewBucket(
                min_x=bucket_x * bucket_size,
                min_y=bucket_y * bucket_size,
                size=bucket_size,
                cell_count=counts[(bucket_x, bucket_y)][0],
                mover_count=counts[(bucket_x, bucket_y)][1],
            )
            for bucket_x, bucket_y in sorted(
                counts,
                key=lambda item: (item[1], item[0]),
            )
        )

    @staticmethod
    def _validate_overview_bucket_size(
        overview_bucket_size: int | None,
    ) -> None:
        if overview_bucket_size is None:
            return
        if (
            not isinstance(overview_bucket_size, int)
            or isinstance(overview_bucket_size, bool)
            or overview_bucket_size <= 0
        ):
            raise ValueError(
                "Overview bucket size must be a positive integer."
            )

    def _add(
        self,
        cell_type: int,
        direction: int,
        x: int,
        y: int,
        activity: _LagActivityRecorder | None = None,
    ) -> _Cell:
        cell = _Cell(self._next_id, cell_type, direction, x, y)
        self._next_id += 1
        self._cells[cell.cell_id] = cell
        self._grid[(x, y)] = cell
        self._type_ids[cell_type].add(cell.cell_id)
        if activity is not None:
            activity.record(x, y, _LAG_SPAWN)
        return cell

    def _delete(
        self,
        cell: _Cell,
        activity: _LagActivityRecorder | None = None,
    ) -> None:
        if self._cells.pop(cell.cell_id, None) is None:
            return
        if activity is not None:
            activity.record(cell.x, cell.y, _LAG_DELETE)
        if self._grid.get((cell.x, cell.y)) is cell:
            self._grid.pop((cell.x, cell.y), None)
        self._type_ids[cell.cell_type].discard(cell.cell_id)

    def _move(
        self,
        cell: _Cell,
        x: int,
        y: int,
        activity: _LagActivityRecorder | None = None,
    ) -> None:
        if cell.cell_id not in self._cells:
            return
        if self._grid.get((cell.x, cell.y)) is cell:
            self._grid.pop((cell.x, cell.y), None)
        self._grid[(x, y)] = cell
        cell.x = x
        cell.y = y
        if activity is not None:
            activity.record(x, y, _LAG_MOVE)

    def _ordered(self, cell_type: int, direction: int) -> list[_Cell]:
        cells = [
            self._cells[cell_id]
            for cell_id in self._type_ids[cell_type]
            if self._cells[cell_id].direction == direction
        ]
        if direction == 0:
            cells.sort(
                key=lambda cell: (
                    self.plan.world_width - cell.x - 1,
                    cell.cell_id,
                )
            )
        elif direction == 1:
            cells.sort(key=lambda cell: (cell.y, cell.cell_id))
        elif direction == 2:
            cells.sort(key=lambda cell: (cell.x, cell.cell_id))
        else:
            cells.sort(
                key=lambda cell: (
                    self.plan.world_height - cell.y - 1,
                    cell.cell_id,
                )
            )
        return cells

    def _generator_step(
        self,
        cell: _Cell,
        activity: _LagActivityRecorder | None = None,
    ) -> None:
        if cell.cell_id not in self._cells:
            return
        dx, dy = OFFSETS[cell.direction]
        front = (cell.x + dx, cell.y + dy)
        back = (cell.x - dx, cell.y - dy)
        if not (
            0 <= front[0] < self.plan.world_width
            and 0 <= front[1] < self.plan.world_height
        ):
            return
        source = self._grid.get(back)
        if source is None:
            return
        target = self._grid.get(front)
        if target is not None:
            success, delete_caller = self._push(
                target,
                cell.direction,
                1,
                cell,
                dont_push=False,
                activity=activity,
            )
            if not success and not delete_caller:
                return
        if self._grid.get(front) is not None:
            return
        self._add(
            source.cell_type,
            source.direction,
            *front,
            activity=activity,
        )

    def _rotate(self, cell: _Cell, amount: int) -> None:
        for dx, dy in OFFSETS:
            target = self._grid.get((cell.x + dx, cell.y + dy))
            if target is not None:
                target.direction = (target.direction + amount) % 4

    def _push(
        self,
        cell: _Cell,
        direction: int,
        force: int,
        original: _Cell,
        *,
        dont_push: bool,
        activity: _LagActivityRecorder | None = None,
    ) -> tuple[bool, bool]:
        """Iterative equivalent of CMMM's recursive straight-line push."""

        parents: list[_PushParent] = []
        current = cell
        current_force = force
        current_dont_push = dont_push
        depth = 0

        while True:
            if activity is not None:
                activity.record(current.x, current.y, _LAG_PUSH)
            if current.cell_id not in self._cells:
                result = (False, False)
                break
            if depth > 1000:
                raise RuntimeError("push recursion exceeded grid")
            if current.cell_type == 8:
                result = (
                    (True, True)
                    if current_force > 0
                    else (False, False)
                )
                break
            if current.cell_type == 6:
                result = (False, False)
                break
            if current.cell_type == 4 and direction not in (
                current.direction,
                (current.direction + 2) % 4,
            ):
                result = (False, False)
                break
            if (
                current.cell_type == 0
                and original is current
                and not current_dont_push
            ):
                result = (False, False)
                break

            if current.cell_type == 3:
                if direction == current.direction:
                    current_force += 1
                elif (direction + 2) % 4 == current.direction:
                    current_force -= 1

            dx, dy = OFFSETS[direction]
            new_x, new_y = current.x + dx, current.y + dy
            if not (
                0 <= new_x < self.plan.world_width
                and 0 <= new_y < self.plan.world_height
            ):
                result = (False, False)
                break
            if original is current and not current_dont_push:
                result = (True, False)
                break
            if current_force < 1:
                result = (False, False)
                break

            target = self._grid.get((new_x, new_y))
            if target is None:
                self._move(
                    current,
                    new_x,
                    new_y,
                    activity=activity,
                )
                result = (True, False)
                break

            parents.append(_PushParent(current, new_x, new_y))
            current = target
            current_dont_push = False
            depth += 1

        result = self._after_push(current, direction, original, result)
        while parents:
            parent = parents.pop()
            success, delete_caller = result
            if delete_caller:
                self._delete(parent.cell, activity=activity)
                result = (True, False)
            elif success:
                self._move(
                    parent.cell,
                    parent.new_x,
                    parent.new_y,
                    activity=activity,
                )
                result = (True, False)
            else:
                result = (False, False)
            result = self._after_push(
                parent.cell,
                direction,
                original,
                result,
            )
        return result

    def _after_push(
        self,
        cell: _Cell,
        direction: int,
        original: _Cell,
        result: tuple[bool, bool],
    ) -> tuple[bool, bool]:
        if (
            cell.cell_type == 3
            and result[0]
            and direction == cell.direction
            and original.cell_type == 3
            and cell.last_updated < self._tick
        ):
            cell.suppressed = True
        return result

    def _step_one(
        self,
        cancel_event: threading.Event | None,
        activity: _LagActivityRecorder | None = None,
    ) -> None:
        self._tick += 1
        processed = 0
        for direction in UPDATE_DIRECTIONS:
            for cell in self._ordered(0, direction):
                if activity is not None:
                    activity.record(cell.x, cell.y, _LAG_GENERATOR)
                self._generator_step(cell, activity=activity)
                processed += 1
                if processed % 4096 == 0:
                    self._cancelled(cancel_event)

        for cell_id in sorted(self._type_ids[1]):
            cell = self._cells.get(cell_id)
            if cell is not None:
                if activity is not None:
                    activity.record(cell.x, cell.y, _LAG_ROTATOR)
                self._rotate(cell, 1)
                processed += 1
                if processed % 4096 == 0:
                    self._cancelled(cancel_event)
        for cell_id in sorted(self._type_ids[2]):
            cell = self._cells.get(cell_id)
            if cell is not None:
                if activity is not None:
                    activity.record(cell.x, cell.y, _LAG_ROTATOR)
                self._rotate(cell, -1)
                processed += 1
                if processed % 4096 == 0:
                    self._cancelled(cancel_event)

        for direction in UPDATE_DIRECTIONS:
            for cell in self._ordered(3, direction):
                if cell.cell_id not in self._cells:
                    continue
                if activity is not None:
                    activity.record(cell.x, cell.y, _LAG_MOVER)
                processed += 1
                if processed % 4096 == 0:
                    self._cancelled(cancel_event)
                if cell.suppressed:
                    cell.suppressed = False
                    continue
                cell.last_updated = self._tick
                self._push(
                    cell,
                    cell.direction,
                    0,
                    cell,
                    dont_push=True,
                    activity=activity,
                )
                cell.suppressed = False

    @staticmethod
    def _cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise PreviewCancelled("Printer preview was cancelled.")


def _iter_sparse_generated_cells(
    code: str,
    *,
    cancel_event: threading.Event | None = None,
    progress: ProgressCallback | None = None,
) -> Iterable[tuple[int, int]]:
    """Decode the sparse run format emitted by :func:`encode_sparse_v3`.

    Unlike ``decode_v3``, this does not allocate one Python object for every
    empty world cell. Printer levels can therefore be previewed in proportion
    to their live machine size rather than their rectangular world area.
    """

    parts = code.strip().split(";")
    if len(parts) < 4 or parts[0] != "V3":
        raise ValueError("not a CMMM V3 level")
    width = decode_base74(parts[1])
    height = decode_base74(parts[2])
    if width <= 0 or height <= 0:
        raise ValueError("CMMM world dimensions must be positive")
    total = width * height
    encoded = parts[3]
    cursor = 0
    position = 0
    previous: int | None = None
    decode_steps = 0

    while cursor < len(encoded):
        if decode_steps % 4096 == 0 and cancel_event is not None:
            if cancel_event.is_set():
                raise PreviewCancelled("Printer preview was cancelled.")
        decode_steps += 1
        character = encoded[cursor]
        if character == ")":
            raise ValueError("unexpected backwards V3 reference")
        if character != "(":
            try:
                value = _ALPHABET_INDEX[character]
            except KeyError as error:
                raise ValueError(
                    f"invalid CMMM V3 character: {character!r}"
                ) from error
            previous = value
            if value < EMPTY:
                yield position, value
            position += 1
            cursor += 1
            continue

        cursor += 1
        distance_start = cursor
        while cursor < len(encoded) and encoded[cursor] not in "()":
            cursor += 1
        if cursor >= len(encoded):
            raise ValueError("unterminated CMMM V3 reference")
        distance_text = encoded[distance_start:cursor]
        if not distance_text:
            raise ValueError("empty CMMM V3 reference distance")
        distance = decode_base74(distance_text)
        delimiter = encoded[cursor]
        cursor += 1
        if delimiter == ")":
            if cursor >= len(encoded):
                raise ValueError("missing CMMM V3 reference count")
            try:
                count = _ALPHABET_INDEX[encoded[cursor]]
            except KeyError as error:
                raise ValueError("invalid CMMM V3 reference count") from error
            cursor += 1
        else:
            count_start = cursor
            while cursor < len(encoded) and encoded[cursor] != ")":
                cursor += 1
            if cursor >= len(encoded):
                raise ValueError("unterminated CMMM V3 reference count")
            count_text = encoded[count_start:cursor]
            if not count_text:
                raise ValueError("empty CMMM V3 reference count")
            count = decode_base74(count_text)
            cursor += 1

        # Printer Studio's sparse encoder only emits distance-zero runs. This
        # restriction is what makes it possible to skip enormous empty spans
        # without materialising a dense decoder history.
        if distance != 0 or previous is None:
            raise ValueError(
                "preview requires Printer Studio sparse V3 run encoding"
            )
        if previous < EMPTY:
            for repeat_position in range(position, position + count):
                if decode_steps % 4096 == 0 and cancel_event is not None:
                    if cancel_event.is_set():
                        raise PreviewCancelled(
                            "Printer preview was cancelled."
                        )
                yield repeat_position, previous
                decode_steps += 1
        position += count
        if progress is not None and position and (
            position == total or position % 262_144 < count + 1
        ):
            progress(
                min(1.0, position / total),
                "Preparing preview cells",
            )

    if position != total:
        raise ValueError(
            f"decoded {position} cells, expected {total}"
        )
