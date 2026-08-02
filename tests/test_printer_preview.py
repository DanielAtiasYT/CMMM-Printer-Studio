from __future__ import annotations

import threading
import unittest
from dataclasses import FrozenInstanceError, replace
from unittest.mock import patch

from test_support import ExactCmmmSimulation, SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.model import Bounds, DrawingSnapshot
from cmmm_printer_studio.printer import (
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_OPTIMIZATION_COMPACT,
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_LEGACY,
    create_plan,
    decode_v3,
    generate_level,
)
from cmmm_printer_studio.printer_preview import (
    CELL_TYPE_NAMES,
    PreviewCancelled,
    PreviewCell,
    PrinterPreviewSimulator,
)


def snapshot_from_rows(rows: list[str]) -> DrawingSnapshot:
    width = len(rows[0])
    sparse_rows = tuple(
        (y, tuple(x for x, value in enumerate(row) if value == "1"))
        for y, row in enumerate(rows)
        if "1" in row
    )
    return DrawingSnapshot(
        bounds=Bounds(0, 0, width - 1, len(rows) - 1),
        pixel_count=sum(len(xs) for _, xs in sparse_rows),
        rows=sparse_rows,
    )


def frame_state(simulator: PrinterPreviewSimulator) -> tuple[
    tuple[int, int, int, int], ...
]:
    return tuple(
        sorted(
            (cell.cell_type, cell.direction, cell.x, cell.y)
            for cell in simulator.snapshot().cells
        )
    )


def reference_state(simulator: ExactCmmmSimulation) -> tuple[
    tuple[int, int, int, int], ...
]:
    return tuple(
        sorted(
            (cell.cell_type, cell.direction, cell.x, cell.y)
            for cell in simulator.cells
            if not cell.deleted
        )
    )


class PrinterPreviewTests(unittest.TestCase):
    def test_cell_names_match_the_real_cmmm_type_order(self) -> None:
        self.assertEqual(
            CELL_TYPE_NAMES,
            (
                "generator",
                "rotator_clockwise",
                "rotator_counterclockwise",
                "mover",
                "slider",
                "push",
                "wall",
                "enemy",
                "trash",
            ),
        )
        self.assertEqual(
            tuple(PreviewCell(index, index, 0, 0, 0).kind for index in range(9)),
            CELL_TYPE_NAMES,
        )

    def test_initial_frame_is_immutable_and_matches_generated_level(self) -> None:
        plan = create_plan(snapshot_from_rows(["101", "010"]), 2)
        simulator = PrinterPreviewSimulator.from_plan(plan)
        frame = simulator.snapshot()
        self.assertEqual(
            simulator.drawing_output_bounds,
            Bounds(
                plan.output_start_x,
                plan.output_first_y,
                plan.output_start_x + plan.drawing_width - 1,
                plan.output_first_y + plan.drawing_height - 1,
            ),
        )
        self.assertEqual(
            simulator.reset_output_bounds,
            Bounds(
                plan.output_start_x + plan.drawing_width,
                plan.output_first_y,
                plan.output_start_x + plan.logical_period - 1,
                plan.output_first_y + plan.drawing_height - 1,
            ),
        )
        self.assertEqual(
            simulator.output_bounds,
            Bounds(
                simulator.drawing_output_bounds.min_x,
                simulator.drawing_output_bounds.min_y,
                simulator.reset_output_bounds.max_x,
                simulator.reset_output_bounds.max_y,
            ),
        )
        without_reset = PrinterPreviewSimulator.from_plan(
            create_plan(snapshot_from_rows(["101", "010"]), 0)
        )
        self.assertIsNone(without_reset.reset_output_bounds)
        self.assertEqual(
            without_reset.output_bounds,
            without_reset.drawing_output_bounds,
        )
        width, height, values = decode_v3(simulator.generated_level.code)
        expected = tuple(
            sorted(
                (
                    (value // 2) % 9,
                    value // 18,
                    index % width,
                    index // width,
                )
                for index, value in enumerate(values)
                if value < 72
            )
        )

        self.assertEqual((width, height), (frame.world_width, frame.world_height))
        self.assertEqual(frame.tick, 0)
        self.assertFalse(frame.playing)
        self.assertEqual(frame.live_cell_count, plan.total_machine_cells)
        self.assertEqual(frame_state(simulator), expected)
        self.assertEqual(
            [cell.cell_id for cell in frame.cells],
            list(range(len(frame.cells))),
        )
        self.assertTrue(all(cell.value < 72 for cell in frame.cells))
        with self.assertRaises(FrozenInstanceError):
            frame.tick = 9  # type: ignore[misc]
        with self.assertRaises(FrozenInstanceError):
            frame.cells[0].x = 9  # type: ignore[misc]

    def test_every_tick_matches_exact_reference_for_all_printer_modes(
        self,
    ) -> None:
        rows = ["10001", "00000", "00100", "00000", "01110"]
        snapshot = snapshot_from_rows(rows)
        cases = [
            (design, optimization, merge)
            for design in (
                PRINTER_DESIGN_SMALLER_LAGGIER,
                PRINTER_DESIGN_LESS_LAGGY_LARGER,
            )
            for optimization in (
                PRINTER_OPTIMIZATION_FULL,
                PRINTER_OPTIMIZATION_COMPACT,
                PRINTER_OPTIMIZATION_LEGACY,
            )
            for merge in (True, False)
            if optimization == PRINTER_OPTIMIZATION_FULL or merge
        ]
        for design, optimization, merge in cases:
            with self.subTest(
                design=design,
                optimization=optimization,
                merge=merge,
            ):
                plan = create_plan(
                    snapshot,
                    3,
                    printer_design=design,
                    optimization_mode=optimization,
                    merge_empty_structure_gaps=merge,
                )
                simulator = PrinterPreviewSimulator(plan)
                width, height, values = decode_v3(
                    simulator.generated_level.code
                )
                reference = ExactCmmmSimulation(values, width, height)
                final_tick = (
                    plan.first_complete_tick + 2 * plan.logical_period
                )
                self.assertEqual(frame_state(simulator), reference_state(reference))
                for tick in range(1, final_tick + 1):
                    simulator.step()
                    reference.step()
                    self.assertEqual(simulator.tick, tick)
                    self.assertEqual(
                        frame_state(simulator),
                        reference_state(reference),
                        f"state mismatch at tick {tick}",
                    )

                expected = tuple((row + "000") for row in rows[::-1])
                self.assertEqual(simulator.output_rows(), expected)

    def test_control_seek_reset_clone_and_existing_level_reuse(self) -> None:
        plan = create_plan(snapshot_from_rows(["1011", "0010"]), 1)
        generated = generate_level(plan)
        with patch(
            "cmmm_printer_studio.printer_preview.generate_level",
            side_effect=AssertionError("level should have been reused"),
        ):
            simulator = PrinterPreviewSimulator.from_plan(
                plan,
                generated_level=generated,
            )

        self.assertFalse(simulator.is_playing)
        self.assertFalse(simulator.step_if_playing().playing)
        self.assertEqual(simulator.tick, 0)
        self.assertTrue(simulator.play().playing)
        simulator.step_if_playing(8)
        self.assertEqual(simulator.tick, 8)
        self.assertTrue(simulator.is_playing)

        cloned = simulator.clone()
        self.assertEqual(cloned.snapshot(), simulator.snapshot())
        cloned.step(2)
        self.assertEqual(cloned.tick, 10)
        self.assertEqual(simulator.tick, 8)

        expected_at_three = PrinterPreviewSimulator(
            plan,
            generated_level=generated,
        ).seek(3)
        actual_at_three = simulator.seek(3)
        self.assertEqual(actual_at_three.cells, expected_at_three.cells)
        self.assertTrue(actual_at_three.playing)
        reset = simulator.reset()
        self.assertEqual(reset.tick, 0)
        self.assertFalse(reset.playing)
        self.assertEqual(reset.cells, PrinterPreviewSimulator(
            plan,
            generated_level=generated,
        ).snapshot().cells)

    def test_stable_ids_and_viewport_culling_support_smooth_animation(
        self,
    ) -> None:
        plan = create_plan(snapshot_from_rows(["11111", "10101"]), 1)
        simulator = PrinterPreviewSimulator(plan)
        before = {cell.cell_id: cell for cell in simulator.snapshot().cells}
        after = {cell.cell_id: cell for cell in simulator.step().cells}
        shared_ids = before.keys() & after.keys()

        self.assertTrue(shared_ids)
        self.assertTrue(
            any(
                (before[cell_id].x, before[cell_id].y)
                != (after[cell_id].x, after[cell_id].y)
                for cell_id in shared_ids
            )
        )
        bounds = simulator.initial_machine_bounds
        visible = Bounds(bounds.min_x, bounds.min_y, bounds.min_x, bounds.min_y)
        culled = simulator.step(0, visible=visible)
        self.assertLessEqual(len(culled.cells), 1)
        self.assertEqual(culled.live_cell_count, len(after))
        self.assertTrue(
            all(visible.contains(cell.x, cell.y) for cell in culled.cells)
        )

    def test_large_sparse_world_builds_from_occupied_cells(self) -> None:
        snapshot = DrawingSnapshot(
            bounds=Bounds(0, 0, 999, 999),
            pixel_count=2,
            rows=((0, (0,)), (999, (999,))),
        )
        plan = create_plan(snapshot, 0)
        simulator = PrinterPreviewSimulator(plan)

        self.assertGreater(plan.world_width * plan.world_height, 2_000_000)
        self.assertEqual(
            simulator.snapshot().live_cell_count,
            plan.total_machine_cells,
        )
        self.assertLess(plan.total_machine_cells, 100)
        simulator.step(3)
        self.assertEqual(simulator.tick, 3)

    def test_validation_cancellation_and_progress(self) -> None:
        plan = create_plan(snapshot_from_rows(["101", "010"]), 1)
        generated = generate_level(plan)
        other_plan = create_plan(snapshot_from_rows(["11"]), 0)
        with self.assertRaisesRegex(ValueError, "does not match"):
            PrinterPreviewSimulator(
                other_plan,
                generated_level=generated,
            )
        wrong_dimensions = replace(
            generated,
            code=generated.code.replace("V3;", "V3;1;1;", 1),
        )
        with self.assertRaisesRegex(ValueError, "dimensions"):
            PrinterPreviewSimulator(
                plan,
                generated_level=wrong_dimensions,
            )

        for value in (-1, 1.5, True):
            with self.subTest(tick=value):
                with self.assertRaises(ValueError):
                    PrinterPreviewSimulator(
                        plan,
                        generated_level=generated,
                    ).step(value)  # type: ignore[arg-type]

        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(PreviewCancelled):
            PrinterPreviewSimulator(
                plan,
                generated_level=generated,
                cancel_event=cancelled,
            )

        progress: list[tuple[float, str]] = []
        simulator = PrinterPreviewSimulator(
            plan,
            generated_level=generated,
            progress=lambda fraction, text: progress.append((fraction, text)),
        )
        simulator.step(
            20,
            progress=lambda fraction, text: progress.append((fraction, text)),
        )
        self.assertEqual(progress[-1][0], 1.0)
        self.assertTrue(any(text == "Preview ready" for _, text in progress))


if __name__ == "__main__":
    unittest.main()
