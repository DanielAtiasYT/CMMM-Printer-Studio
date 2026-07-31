from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable, Iterator


CHUNK_SIZE = 32
CHUNK_BITS = CHUNK_SIZE * CHUNK_SIZE


@dataclass(frozen=True, slots=True)
class Bounds:
    min_x: int
    min_y: int
    max_x: int
    max_y: int

    @property
    def width(self) -> int:
        return self.max_x - self.min_x + 1

    @property
    def height(self) -> int:
        return self.max_y - self.min_y + 1

    def contains(self, x: int, y: int) -> bool:
        return (
            self.min_x <= x <= self.max_x
            and self.min_y <= y <= self.max_y
        )


@dataclass(frozen=True, slots=True)
class DrawingSnapshot:
    bounds: Bounds
    pixel_count: int
    # Sparse normalized rows: (normalized_y, sorted normalized_x values).
    rows: tuple[tuple[int, tuple[int, ...]], ...]

    @property
    def width(self) -> int:
        return self.bounds.width

    @property
    def height(self) -> int:
        return self.bounds.height

    def row_map(self) -> dict[int, tuple[int, ...]]:
        return dict(self.rows)


class SparseBitmap:
    """An effectively unbounded bitmap stored as sparse 32x32 bit chunks."""

    def __init__(self, pixels: Iterable[tuple[int, int]] = ()) -> None:
        self._chunks: dict[tuple[int, int], int] = {}
        self._count = 0
        self._bounds_cache: Bounds | None = None
        self._bounds_dirty = False
        for x, y in pixels:
            self.set(x, y, True)

    @staticmethod
    def _location(x: int, y: int) -> tuple[int, int, int]:
        chunk_x = x // CHUNK_SIZE
        chunk_y = y // CHUNK_SIZE
        local_x = x - chunk_x * CHUNK_SIZE
        local_y = y - chunk_y * CHUNK_SIZE
        bit = local_y * CHUNK_SIZE + local_x
        return chunk_x, chunk_y, bit

    def __len__(self) -> int:
        return self._count

    def __bool__(self) -> bool:
        return self._count > 0

    def has(self, x: int, y: int) -> bool:
        chunk_x, chunk_y, bit = self._location(x, y)
        return bool(self._chunks.get((chunk_x, chunk_y), 0) & (1 << bit))

    def set(self, x: int, y: int, value: bool) -> bool:
        """Set one pixel and return True only when the bitmap changed."""
        chunk_x, chunk_y, bit = self._location(x, y)
        key = (chunk_x, chunk_y)
        old_mask = self._chunks.get(key, 0)
        flag = 1 << bit
        existed = bool(old_mask & flag)
        if existed == value:
            return False

        if value:
            self._chunks[key] = old_mask | flag
            self._count += 1
            if self._bounds_cache is None or self._bounds_dirty:
                # Defer a full recomputation if removals already dirtied it.
                if self._bounds_cache is None and not self._bounds_dirty:
                    self._bounds_cache = Bounds(x, y, x, y)
            else:
                bounds = self._bounds_cache
                self._bounds_cache = Bounds(
                    min(bounds.min_x, x),
                    min(bounds.min_y, y),
                    max(bounds.max_x, x),
                    max(bounds.max_y, y),
                )
        else:
            new_mask = old_mask & ~flag
            if new_mask:
                self._chunks[key] = new_mask
            else:
                self._chunks.pop(key, None)
            self._count -= 1
            bounds = self._bounds_cache
            if (
                bounds is None
                or x in (bounds.min_x, bounds.max_x)
                or y in (bounds.min_y, bounds.max_y)
            ):
                self._bounds_dirty = True
            if self._count == 0:
                self._bounds_cache = None
                self._bounds_dirty = False
        return True

    def clear(self) -> None:
        self._chunks.clear()
        self._count = 0
        self._bounds_cache = None
        self._bounds_dirty = False

    def replace(self, pixels: Iterable[tuple[int, int]]) -> None:
        self.clear()
        for x, y in pixels:
            self.set(x, y, True)

    def iter_pixels(self, visible: Bounds | None = None) -> Iterator[tuple[int, int]]:
        if not self._chunks:
            return

        if visible is None:
            chunk_min_x = chunk_min_y = None
            chunk_max_x = chunk_max_y = None
        else:
            chunk_min_x = visible.min_x // CHUNK_SIZE
            chunk_min_y = visible.min_y // CHUNK_SIZE
            chunk_max_x = visible.max_x // CHUNK_SIZE
            chunk_max_y = visible.max_y // CHUNK_SIZE

        for (chunk_x, chunk_y), stored_mask in self._chunks.items():
            if visible is not None and not (
                chunk_min_x <= chunk_x <= chunk_max_x
                and chunk_min_y <= chunk_y <= chunk_max_y
            ):
                continue
            mask = stored_mask
            while mask:
                lowest = mask & -mask
                bit = lowest.bit_length() - 1
                local_y, local_x = divmod(bit, CHUNK_SIZE)
                x = chunk_x * CHUNK_SIZE + local_x
                y = chunk_y * CHUNK_SIZE + local_y
                if visible is None or visible.contains(x, y):
                    yield x, y
                mask ^= lowest

    def iter_chunks(
        self, visible: Bounds | None = None
    ) -> Iterator[tuple[int, int, int]]:
        for (chunk_x, chunk_y), mask in self._chunks.items():
            if visible is not None:
                chunk_bounds = Bounds(
                    chunk_x * CHUNK_SIZE,
                    chunk_y * CHUNK_SIZE,
                    chunk_x * CHUNK_SIZE + CHUNK_SIZE - 1,
                    chunk_y * CHUNK_SIZE + CHUNK_SIZE - 1,
                )
                if (
                    chunk_bounds.max_x < visible.min_x
                    or chunk_bounds.min_x > visible.max_x
                    or chunk_bounds.max_y < visible.min_y
                    or chunk_bounds.min_y > visible.max_y
                ):
                    continue
            yield chunk_x, chunk_y, mask

    def bounds(self) -> Bounds | None:
        if self._count == 0:
            return None
        if not self._bounds_dirty and self._bounds_cache is not None:
            return self._bounds_cache
        iterator = self.iter_pixels()
        first_x, first_y = next(iterator)
        min_x = max_x = first_x
        min_y = max_y = first_y
        for x, y in iterator:
            min_x = min(min_x, x)
            min_y = min(min_y, y)
            max_x = max(max_x, x)
            max_y = max(max_y, y)
        self._bounds_cache = Bounds(min_x, min_y, max_x, max_y)
        self._bounds_dirty = False
        return self._bounds_cache

    def snapshot(self) -> DrawingSnapshot | None:
        bounds = self.bounds()
        if bounds is None:
            return None
        grouped: dict[int, list[int]] = {}
        for x, y in self.iter_pixels():
            normalized_y = y - bounds.min_y
            grouped.setdefault(normalized_y, []).append(x - bounds.min_x)
        rows = tuple(
            (y, tuple(sorted(xs))) for y, xs in sorted(grouped.items())
        )
        return DrawingSnapshot(bounds, self._count, rows)

    def to_row_runs(self) -> list[dict[str, object]]:
        grouped: dict[int, list[int]] = {}
        for x, y in self.iter_pixels():
            grouped.setdefault(y, []).append(x)
        encoded: list[dict[str, object]] = []
        for y, xs in sorted(grouped.items()):
            sorted_xs = sorted(xs)
            runs: list[list[int]] = []
            start = previous = sorted_xs[0]
            for x in sorted_xs[1:]:
                if x == previous + 1:
                    previous = x
                    continue
                runs.append([start, previous - start + 1])
                start = previous = x
            runs.append([start, previous - start + 1])
            encoded.append({"y": y, "runs": runs})
        return encoded

    @classmethod
    def from_row_runs(
        cls, encoded_rows: Iterable[dict[str, object]]
    ) -> "SparseBitmap":
        bitmap = cls()
        for encoded_row in encoded_rows:
            y = int(encoded_row["y"])
            raw_runs = encoded_row.get("runs", [])
            if not isinstance(raw_runs, list):
                raise ValueError("row runs must be a list")
            for raw_run in raw_runs:
                if not isinstance(raw_run, list) or len(raw_run) != 2:
                    raise ValueError("each row run must be [start, length]")
                start, length = int(raw_run[0]), int(raw_run[1])
                if length <= 0:
                    raise ValueError("run lengths must be positive")
                for x in range(start, start + length):
                    bitmap.set(x, y, True)
        return bitmap


@dataclass(slots=True)
class PixelCommand:
    label: str
    before: dict[tuple[int, int], bool]
    after: dict[tuple[int, int], bool]

    def undo(self, bitmap: SparseBitmap) -> None:
        for (x, y), value in self.before.items():
            bitmap.set(x, y, value)

    def redo(self, bitmap: SparseBitmap) -> None:
        for (x, y), value in self.after.items():
            bitmap.set(x, y, value)


class UndoHistory:
    def __init__(self, limit: int = 100) -> None:
        self.limit = limit
        self._undo: list[PixelCommand] = []
        self._redo: list[PixelCommand] = []

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    @property
    def undo_label(self) -> str:
        return self._undo[-1].label if self._undo else ""

    @property
    def redo_label(self) -> str:
        return self._redo[-1].label if self._redo else ""

    def push(self, command: PixelCommand) -> None:
        if not command.after:
            return
        self._undo.append(command)
        if len(self._undo) > self.limit:
            self._undo.pop(0)
        self._redo.clear()

    def undo(self, bitmap: SparseBitmap) -> PixelCommand | None:
        if not self._undo:
            return None
        command = self._undo.pop()
        command.undo(bitmap)
        self._redo.append(command)
        return command

    def redo(self, bitmap: SparseBitmap) -> PixelCommand | None:
        if not self._redo:
            return None
        command = self._redo.pop()
        command.redo(bitmap)
        self._undo.append(command)
        return command

    def clear(self) -> None:
        self._undo.clear()
        self._redo.clear()


def bresenham(
    start: tuple[int, int], end: tuple[int, int]
) -> Iterator[tuple[int, int]]:
    x0, y0 = start
    x1, y1 = end
    delta_x = abs(x1 - x0)
    step_x = 1 if x0 < x1 else -1
    delta_y = -abs(y1 - y0)
    step_y = 1 if y0 < y1 else -1
    error = delta_x + delta_y
    while True:
        yield x0, y0
        if x0 == x1 and y0 == y1:
            break
        doubled = 2 * error
        if doubled >= delta_y:
            error += delta_y
            x0 += step_x
        if doubled <= delta_x:
            error += delta_x
            y0 += step_y
