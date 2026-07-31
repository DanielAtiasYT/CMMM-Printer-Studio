from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
SOURCE_ROOT = PROJECT_ROOT / "src"
if str(SOURCE_ROOT) not in sys.path:
    sys.path.insert(0, str(SOURCE_ROOT))


@dataclass(eq=False)
class Cell:
    cell_type: int
    direction: int
    x: int
    y: int
    last_updated: int = -1
    suppressed: bool = False
    deleted: bool = False


OFFSETS = ((1, 0), (0, -1), (-1, 0), (0, 1))


class ExactCmmmSimulation:
    """Small exact simulator for the CMMM cell types used by the printer."""

    def __init__(self, values: list[int], width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.tick = 0
        self.cells: list[Cell] = []
        self.grid: dict[tuple[int, int], Cell] = {}
        for index, value in enumerate(values):
            if value < 72:
                self.add(
                    (value // 2) % 9,
                    value // 18,
                    index % width,
                    index // width,
                )

    def add(self, cell_type: int, direction: int, x: int, y: int) -> Cell:
        cell = Cell(cell_type, direction, x, y)
        self.cells.append(cell)
        self.grid[(x, y)] = cell
        return cell

    def delete(self, cell: Cell) -> None:
        if cell.deleted:
            return
        cell.deleted = True
        self.grid.pop((cell.x, cell.y), None)

    def move(self, cell: Cell, x: int, y: int) -> None:
        if cell.deleted:
            return
        self.grid.pop((cell.x, cell.y), None)
        self.grid[(x, y)] = cell
        cell.x = x
        cell.y = y

    def push(
        self,
        cell: Cell,
        direction: int,
        force: int,
        original: Cell,
        dont_push: bool = False,
        depth: int = 0,
    ) -> tuple[bool, bool]:
        if cell.deleted:
            return False, False
        if depth > 1000:
            raise RuntimeError("push recursion exceeded grid")

        if cell.cell_type == 8:
            return (True, True) if force > 0 else (False, False)
        if cell.cell_type == 6:
            return False, False
        if cell.cell_type == 4 and direction not in (
            cell.direction,
            (cell.direction + 2) % 4,
        ):
            return False, False
        if cell.cell_type == 0 and original is cell and not dont_push:
            return False, False

        if cell.cell_type == 3:
            if direction == cell.direction:
                force += 1
            elif (direction + 2) % 4 == cell.direction:
                force -= 1

        dx, dy = OFFSETS[direction]
        new_x, new_y = cell.x + dx, cell.y + dy
        if not (0 <= new_x < self.width and 0 <= new_y < self.height):
            result = (False, False)
        elif original is cell and not dont_push:
            result = (True, False)
        elif force < 1:
            result = (False, False)
        else:
            target = self.grid.get((new_x, new_y))
            if target is None:
                self.move(cell, new_x, new_y)
                result = (True, False)
            else:
                success, delete_caller = self.push(
                    target,
                    direction,
                    force,
                    original,
                    False,
                    depth + 1,
                )
                if delete_caller:
                    self.delete(cell)
                    result = (True, False)
                elif success:
                    self.move(cell, new_x, new_y)
                    result = (True, False)
                else:
                    result = (False, False)

        if (
            cell.cell_type == 3
            and result[0]
            and direction == cell.direction
            and original.cell_type == 3
            and cell.last_updated < self.tick
        ):
            cell.suppressed = True
        return result

    def generator_step(self, cell: Cell) -> None:
        if cell.deleted:
            return
        dx, dy = OFFSETS[cell.direction]
        front = (cell.x + dx, cell.y + dy)
        back = (cell.x - dx, cell.y - dy)
        if not (
            0 <= front[0] < self.width
            and 0 <= front[1] < self.height
        ):
            return
        source = self.grid.get(back)
        if source is None:
            return
        target = self.grid.get(front)
        if target is not None:
            success, delete_caller = self.push(
                target,
                cell.direction,
                1,
                cell,
                False,
            )
            if not success and not delete_caller:
                return
        if self.grid.get(front) is not None:
            return
        self.add(source.cell_type, source.direction, *front)

    def rotate(self, cell: Cell, amount: int) -> None:
        for dx, dy in OFFSETS:
            target = self.grid.get((cell.x + dx, cell.y + dy))
            if target is not None:
                target.direction = (target.direction + amount) % 4

    def ordered(self, cell_type: int, direction: int) -> list[Cell]:
        cells = [
            cell
            for cell in self.cells
            if not cell.deleted
            and cell.cell_type == cell_type
            and cell.direction == direction
        ]
        if direction == 0:
            cells.sort(key=lambda cell: self.width - cell.x - 1)
        elif direction == 1:
            cells.sort(key=lambda cell: cell.y)
        elif direction == 2:
            cells.sort(key=lambda cell: cell.x)
        else:
            cells.sort(key=lambda cell: self.height - cell.y - 1)
        return list(cells)

    def step(self) -> None:
        self.tick += 1
        for direction in (0, 2, 3, 1):
            for cell in self.ordered(0, direction):
                self.generator_step(cell)
        for cell in list(self.cells):
            if not cell.deleted and cell.cell_type == 1:
                self.rotate(cell, 1)
        for cell in list(self.cells):
            if not cell.deleted and cell.cell_type == 2:
                self.rotate(cell, -1)
        for direction in (0, 2, 3, 1):
            for cell in self.ordered(3, direction):
                if cell.deleted:
                    continue
                if cell.suppressed:
                    cell.suppressed = False
                    continue
                cell.last_updated = self.tick
                self.push(cell, cell.direction, 0, cell, True)
                cell.suppressed = False

    def mover_row(self, y: int, start: int, end: int) -> str:
        return "".join(
            "1"
            if (cell := self.grid.get((x, y))) is not None
            and cell.cell_type == 3
            else "0"
            for x in range(start, end)
        )

    def fixed_topology(self) -> tuple[tuple[int, int, int], ...]:
        return tuple(
            sorted(
                (cell.cell_type, cell.x, cell.y)
                for cell in self.cells
                if not cell.deleted and cell.cell_type != 3
            )
        )
