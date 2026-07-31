from __future__ import annotations

import random
import unittest

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.model import (
    Bounds,
    PixelCommand,
    SparseBitmap,
    UndoHistory,
    bresenham,
)


class SparseBitmapTests(unittest.TestCase):
    def test_negative_coordinates_and_boundary_shrink(self) -> None:
        bitmap = SparseBitmap(
            {
                (-33, -65),
                (-1, 0),
                (0, 0),
                (31, 31),
                (32, 32),
                (70, -4),
            }
        )
        self.assertEqual(
            bitmap.bounds(),
            Bounds(-33, -65, 70, 32),
        )
        bitmap.set(-33, -65, False)
        bitmap.set(70, -4, False)
        self.assertEqual(bitmap.bounds(), Bounds(-1, 0, 32, 32))
        self.assertEqual(
            set(bitmap.iter_pixels(Bounds(-2, -2, 1, 1))),
            {(-1, 0), (0, 0)},
        )

    def test_random_operations_match_reference_set(self) -> None:
        randomizer = random.Random(0xC0DE)
        bitmap = SparseBitmap()
        reference: set[tuple[int, int]] = set()
        for operation in range(3_000):
            point = (
                randomizer.randint(-100, 100),
                randomizer.randint(-100, 100),
            )
            value = bool(randomizer.getrandbits(1))
            expected_change = (point in reference) != value
            self.assertEqual(bitmap.set(*point, value), expected_change)
            if value:
                reference.add(point)
            else:
                reference.discard(point)
            if operation % 97 == 0:
                self.assertEqual(set(bitmap.iter_pixels()), reference)
                self.assertEqual(len(bitmap), len(reference))
        self.assertEqual(set(bitmap.iter_pixels()), reference)

    def test_snapshot_normalizes_and_preserves_blank_rows(self) -> None:
        bitmap = SparseBitmap({(-4, 7), (2, 7), (-1, 10)})
        snapshot = bitmap.snapshot()
        self.assertIsNotNone(snapshot)
        assert snapshot is not None
        self.assertEqual(snapshot.bounds, Bounds(-4, 7, 2, 10))
        self.assertEqual((snapshot.width, snapshot.height), (7, 4))
        self.assertEqual(
            snapshot.rows,
            ((0, (0, 6)), (3, (3,))),
        )

    def test_row_run_roundtrip_is_deterministic(self) -> None:
        pixels = {
            (-5, 2),
            (-4, 2),
            (-3, 2),
            (8, 2),
            (4, 9),
            (6, 9),
        }
        first = SparseBitmap(pixels)
        encoded = first.to_row_runs()
        second = SparseBitmap.from_row_runs(encoded)
        self.assertEqual(set(second.iter_pixels()), pixels)
        self.assertEqual(second.to_row_runs(), encoded)
        with self.assertRaises(ValueError):
            SparseBitmap.from_row_runs([{"y": 0, "runs": [[1, 0]]}])

    def test_undo_redo_and_history_limit(self) -> None:
        bitmap = SparseBitmap()
        history = UndoHistory(limit=2)
        commands = []
        for x in range(3):
            command = PixelCommand(
                label=f"draw {x}",
                before={(x, 0): False},
                after={(x, 0): True},
            )
            command.redo(bitmap)
            history.push(command)
            commands.append(command)
        self.assertEqual(set(bitmap.iter_pixels()), {(0, 0), (1, 0), (2, 0)})
        self.assertEqual(history.undo_label, "draw 2")
        history.undo(bitmap)
        history.undo(bitmap)
        self.assertFalse(history.can_undo)
        self.assertEqual(set(bitmap.iter_pixels()), {(0, 0)})
        history.redo(bitmap)
        self.assertEqual(set(bitmap.iter_pixels()), {(0, 0), (1, 0)})

    def test_bresenham_has_endpoints_and_no_gaps(self) -> None:
        cases = (
            ((0, 0), (0, 0)),
            ((0, 0), (9, 3)),
            ((9, 3), (0, 0)),
            ((-8, 5), (4, -11)),
            ((2, -7), (2, 12)),
        )
        for start, end in cases:
            with self.subTest(start=start, end=end):
                points = list(bresenham(start, end))
                self.assertEqual(points[0], start)
                self.assertEqual(points[-1], end)
                for first, second in zip(points, points[1:]):
                    self.assertEqual(
                        max(
                            abs(second[0] - first[0]),
                            abs(second[1] - first[1]),
                        ),
                        1,
                    )


if __name__ == "__main__":
    unittest.main()
