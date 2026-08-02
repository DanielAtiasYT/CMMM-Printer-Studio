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
    LAG_WORK_WEIGHTS,
    MAX_EXACT_LAG_CELL_TICKS,
    LagHeatmap,
    LagHeatPoint,
    PreviewCancelled,
    PreviewCell,
    PreviewOverviewBucket,
    PrinterPreviewSimulator,
    _LAG_DELETE,
    _LAG_GENERATOR,
    _LAG_MOVE,
    _LAG_MOVER,
    _LAG_PUSH,
    _LAG_ROTATOR,
    _LAG_SPAWN,
    _LagActivityRecorder,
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

    def test_overview_buckets_are_filtered_aggregated_and_deterministic(
        self,
    ) -> None:
        plan = create_plan(snapshot_from_rows(["11111", "10101"]), 2)
        simulator = PrinterPreviewSimulator(plan)
        detailed = simulator.snapshot()
        x_values = sorted({cell.x for cell in detailed.cells})
        cutoff_x = x_values[len(x_values) // 2]
        machine = simulator.initial_machine_bounds
        visible = Bounds(
            machine.min_x,
            machine.min_y,
            cutoff_x,
            machine.max_y,
        )
        bucket_size = 16

        expected_counts: dict[tuple[int, int], list[int]] = {}
        for cell in detailed.cells:
            if not visible.contains(cell.x, cell.y):
                continue
            key = (cell.x // bucket_size, cell.y // bucket_size)
            counts = expected_counts.setdefault(key, [0, 0])
            counts[0] += 1
            counts[1] += int(cell.is_mover)
        expected = tuple(
            PreviewOverviewBucket(
                min_x=bucket_x * bucket_size,
                min_y=bucket_y * bucket_size,
                size=bucket_size,
                cell_count=expected_counts[(bucket_x, bucket_y)][0],
                mover_count=expected_counts[(bucket_x, bucket_y)][1],
            )
            for bucket_x, bucket_y in sorted(
                expected_counts,
                key=lambda item: (item[1], item[0]),
            )
        )

        overview = simulator.snapshot(
            visible,
            overview_bucket_size=bucket_size,
        )
        self.assertEqual(overview.cells, ())
        self.assertEqual(overview.overview_buckets, expected)
        self.assertEqual(
            overview.overview_buckets,
            simulator.snapshot(
                visible,
                overview_bucket_size=bucket_size,
            ).overview_buckets,
        )
        self.assertEqual(overview.live_cell_count, detailed.live_cell_count)
        self.assertEqual(overview.mover_count, detailed.mover_count)
        self.assertGreater(sum(item.cell_count for item in expected), 0)
        self.assertLess(
            sum(item.cell_count for item in expected),
            detailed.live_cell_count,
        )
        self.assertTrue(any(item.cell_count > 1 for item in expected))
        with self.assertRaises(FrozenInstanceError):
            overview.overview_buckets[0].cell_count = 99  # type: ignore[misc]

    def test_overview_mode_propagates_through_control_operations(self) -> None:
        plan = create_plan(snapshot_from_rows(["1011", "0010"]), 1)
        simulator = PrinterPreviewSimulator(plan)
        visible = simulator.initial_machine_bounds
        bucket_size = 8

        playing = simulator.play(
            visible,
            overview_bucket_size=bucket_size,
        )
        self.assertTrue(playing.playing)
        self.assertEqual(playing.cells, ())
        self.assertTrue(playing.overview_buckets)

        stepped = simulator.step_if_playing(
            2,
            visible=visible,
            overview_bucket_size=bucket_size,
        )
        self.assertEqual(stepped.tick, 2)
        self.assertEqual(stepped.cells, ())
        self.assertTrue(stepped.overview_buckets)

        paused = simulator.pause(
            visible,
            overview_bucket_size=bucket_size,
        )
        self.assertFalse(paused.playing)
        unchanged = simulator.step_if_playing(
            visible=visible,
            overview_bucket_size=bucket_size,
        )
        self.assertEqual(unchanged.tick, 2)
        self.assertEqual(unchanged.cells, ())

        sought = simulator.seek(
            3,
            visible=visible,
            overview_bucket_size=bucket_size,
        )
        self.assertEqual(sought.tick, 3)
        self.assertEqual(sought.cells, ())
        reset = simulator.reset(
            visible=visible,
            overview_bucket_size=bucket_size,
        )
        self.assertEqual(reset.tick, 0)
        self.assertFalse(reset.playing)
        self.assertEqual(reset.cells, ())
        self.assertTrue(reset.overview_buckets)

    def test_overview_bucket_size_validation_precedes_state_changes(
        self,
    ) -> None:
        plan = create_plan(snapshot_from_rows(["101", "010"]), 1)
        invalid_values = (0, -1, True, 1.5, "4")
        for value in invalid_values:
            with self.subTest(value=value):
                simulator = PrinterPreviewSimulator(plan)
                simulator.step()
                before = simulator.snapshot()
                operations = (
                    lambda: simulator.snapshot(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.play(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.pause(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.toggle_play(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.step(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.step_if_playing(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.seek(
                        0,
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                    lambda: simulator.reset(
                        overview_bucket_size=value,  # type: ignore[arg-type]
                    ),
                )
                for operation in operations:
                    with self.assertRaisesRegex(
                        ValueError,
                        "positive integer",
                    ):
                        operation()
                    self.assertEqual(simulator.snapshot(), before)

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

    def test_lag_heatmap_is_deterministic_non_destructive_and_meaningful(
        self,
    ) -> None:
        plan = create_plan(
            snapshot_from_rows(["11111", "10101", "01110"]),
            2,
        )
        simulator = PrinterPreviewSimulator(plan)
        simulator.step(3)
        before = simulator.snapshot()
        progress: list[tuple[float, str]] = []

        first = simulator.analyze_lag(
            24,
            max_buckets=100_000,
            progress=lambda fraction, message: progress.append(
                (fraction, message)
            ),
        )
        second = simulator.analyze_lag(24, max_buckets=100_000)

        self.assertIsInstance(first, LagHeatmap)
        self.assertEqual(first, second)
        self.assertEqual(simulator.snapshot(), before)
        self.assertEqual(first.ticks, 24)
        self.assertFalse(first.approximate)
        self.assertEqual(first.bucket_size, 1)
        self.assertTrue(first.points)
        self.assertEqual(
            first.total_activity,
            sum(point.activity for point in first.points),
        )
        self.assertEqual(
            first.peak_activity,
            max(point.activity for point in first.points),
        )
        self.assertGreater(first.reference_activity, 0)
        self.assertLessEqual(first.reference_activity, first.peak_activity)
        self.assertGreaterEqual(
            first.peak_tick_workload,
            first.average_tick_workload,
        )
        self.assertLessEqual(first.peak_tick_workload, first.workload)
        self.assertEqual(
            first.average_workload_per_tick,
            first.workload / first.ticks,
        )
        self.assertEqual(
            [(point.y, point.x) for point in first.points],
            sorted((point.y, point.x) for point in first.points),
        )
        for point in first.points:
            self.assertEqual(
                point.activity,
                point.generator_updates * LAG_WORK_WEIGHTS["generator"]
                + point.rotator_updates * LAG_WORK_WEIGHTS["rotator"]
                + point.mover_updates * LAG_WORK_WEIGHTS["mover"]
                + point.push_visits * LAG_WORK_WEIGHTS["push"]
                + point.spawns * LAG_WORK_WEIGHTS["spawn"]
                + point.deletes * LAG_WORK_WEIGHTS["delete"]
                + point.moves * LAG_WORK_WEIGHTS["move"],
            )
            self.assertEqual(point.workload, point.activity)
            self.assertGreaterEqual(
                point.peak_tick_workload,
                point.average_tick_workload,
            )
            self.assertLessEqual(point.peak_tick_workload, point.workload)
            self.assertEqual(
                point.average_workload_per_tick,
                point.workload / first.ticks,
            )
            self.assertEqual(
                point.total_events,
                point.generator_updates
                + point.rotator_updates
                + point.mover_updates
                + point.push_visits
                + point.spawns
                + point.deletes
                + point.moves,
            )
            self.assertIn(
                point.dominant_cause,
                (*LAG_WORK_WEIGHTS, "none"),
            )
        category_totals = (
            sum(point.generator_updates for point in first.points),
            sum(point.rotator_updates for point in first.points),
            sum(point.mover_updates for point in first.points),
            sum(point.push_visits for point in first.points),
            sum(point.spawns for point in first.points),
            sum(point.deletes for point in first.points),
            sum(point.moves for point in first.points),
        )
        self.assertTrue(all(total > 0 for total in category_totals))
        self.assertGreater(
            first.peak_activity,
            min(point.activity for point in first.points),
        )
        self.assertEqual(progress[0], (0.0, "Preparing lag heatmap"))
        self.assertEqual(progress[-1][0], 1.0)
        with self.assertRaises(FrozenInstanceError):
            first.points[0].activity = 0  # type: ignore[misc]

    def test_lag_workload_fixture_has_exact_scores_and_explanations(
        self,
    ) -> None:
        recorder = _LagActivityRecorder(bucket_size=1)
        fixture_ticks = (
            (
                (_LAG_GENERATOR, 2),
                (_LAG_ROTATOR, 1),
                (_LAG_MOVER, 3),
            ),
            ((_LAG_PUSH, 4),),
            (
                (_LAG_SPAWN, 1),
                (_LAG_DELETE, 2),
                (_LAG_MOVE, 3),
            ),
        )
        for fixture in fixture_ticks:
            for counter, amount in fixture:
                recorder.record(7, 11, counter, amount)
            recorder.commit_tick()

        heatmap = recorder.finish(3)
        self.assertEqual(len(heatmap.points), 1)
        point = heatmap.points[0]
        self.assertIsInstance(point, LagHeatPoint)
        self.assertEqual((point.x, point.y), (7, 11))
        self.assertEqual(point.total_events, 16)
        self.assertEqual(point.grid_mutations, 6)
        self.assertEqual(
            point.workload_breakdown,
            (
                ("generator", 2),
                ("rotator", 3),
                ("mover", 3),
                ("push", 20),
                ("spawn", 8),
                ("delete", 14),
                ("move", 18),
            ),
        )
        self.assertEqual(point.workload, 68)
        self.assertEqual(point.weighted_score, 68)
        self.assertEqual(point.dominant_cause, "push")
        self.assertEqual(point.sample_ticks, 3)
        self.assertEqual(point.peak_tick_workload, 40)
        self.assertAlmostEqual(point.average_tick_workload, 68 / 3)

        self.assertEqual(heatmap.total_events, 16)
        self.assertEqual(heatmap.total_grid_mutations, 6)
        self.assertEqual(heatmap.total_generator_updates, 2)
        self.assertEqual(heatmap.total_rotator_updates, 1)
        self.assertEqual(heatmap.total_mover_updates, 3)
        self.assertEqual(heatmap.total_push_visits, 4)
        self.assertEqual(heatmap.total_spawns, 1)
        self.assertEqual(heatmap.total_deletes, 2)
        self.assertEqual(heatmap.total_moves, 3)
        self.assertEqual(heatmap.workload, 68)
        self.assertEqual(heatmap.weighted_score, 68)
        self.assertEqual(heatmap.dominant_cause, "push")
        self.assertEqual(heatmap.peak_activity, 68)
        self.assertEqual(heatmap.reference_activity, 68)
        self.assertEqual(heatmap.peak_tick_workload, 40)
        self.assertAlmostEqual(heatmap.average_tick_workload, 68 / 3)

    def test_lag_tick_peak_is_concurrent_not_sum_of_region_peaks(self) -> None:
        recorder = _LagActivityRecorder(bucket_size=1)
        recorder.record(0, 0, _LAG_PUSH, 10)  # 50 work
        recorder.record(1, 0, _LAG_GENERATOR, 2)  # 2 work
        recorder.commit_tick()
        recorder.record(1, 0, _LAG_MOVE, 8)  # 48 work
        recorder.commit_tick()

        heatmap = recorder.finish(2)
        points = {(point.x, point.y): point for point in heatmap.points}
        self.assertEqual(points[(0, 0)].peak_tick_workload, 50)
        self.assertEqual(points[(1, 0)].peak_tick_workload, 48)
        self.assertEqual(heatmap.peak_tick_workload, 52)
        self.assertNotEqual(
            heatmap.peak_tick_workload,
            sum(point.peak_tick_workload for point in heatmap.points),
        )
        self.assertEqual(heatmap.average_tick_workload, 50.0)
        self.assertEqual(points[(0, 0)].average_tick_workload, 25.0)
        self.assertEqual(points[(1, 0)].average_tick_workload, 25.0)

    def test_lag_warmup_is_unrecorded_deterministic_and_non_destructive(
        self,
    ) -> None:
        simulator = PrinterPreviewSimulator(
            create_plan(snapshot_from_rows(["11111", "10101"]), 2)
        )
        simulator.step(3)
        before = simulator.snapshot()

        warmed = simulator.analyze_lag(
            7,
            warmup_ticks=11,
            max_buckets=100_000,
        )
        repeat = simulator.analyze_lag(
            7,
            warmup_ticks=11,
            max_buckets=100_000,
        )
        manually_warmed = simulator.clone()
        manually_warmed.step(11)
        direct = manually_warmed.analyze_lag(7, max_buckets=100_000)

        self.assertEqual(warmed, repeat)
        self.assertEqual(simulator.snapshot(), before)
        self.assertEqual(warmed.warmup_ticks, 11)
        self.assertEqual(direct.warmup_ticks, 0)
        self.assertEqual(warmed.points, direct.points)
        self.assertEqual(warmed.total_activity, direct.total_activity)
        self.assertEqual(warmed.workload_breakdown, direct.workload_breakdown)

        live_cells = before.live_cell_count
        with patch(
            "cmmm_printer_studio.printer_preview."
            "MAX_EXACT_LAG_CELL_TICKS",
            live_cells,
        ), patch.object(
            simulator,
            "clone",
            side_effect=AssertionError("warmup must count toward budget"),
        ):
            estimated = simulator.analyze_lag(1, warmup_ticks=1)
        self.assertTrue(estimated.approximate)
        self.assertEqual(estimated.warmup_ticks, 1)
        self.assertEqual(MAX_EXACT_LAG_CELL_TICKS, 1_250_000)

    def test_large_lag_profile_uses_deterministic_structural_fallback(
        self,
    ) -> None:
        simulator = PrinterPreviewSimulator(
            create_plan(
                snapshot_from_rows(["11111", "10101", "01110"]),
                2,
            )
        )
        simulator.step(3)
        before = simulator.snapshot()
        progress: list[tuple[float, str]] = []

        with patch(
            "cmmm_printer_studio.printer_preview."
            "MAX_EXACT_LAG_CELL_TICKS",
            0,
        ), patch.object(
            simulator,
            "clone",
            side_effect=AssertionError("fallback must not clone"),
        ):
            first = simulator.analyze_lag(
                84,
                max_buckets=100_000,
                progress=lambda fraction, message: progress.append(
                    (fraction, message)
                ),
            )
            second = simulator.analyze_lag(84, max_buckets=100_000)

        self.assertTrue(first.approximate)
        self.assertEqual(first, second)
        self.assertEqual(simulator.snapshot(), before)
        self.assertTrue(first.points)
        self.assertEqual(first.bucket_size, 1)
        self.assertEqual(
            first.total_activity,
            sum(point.activity for point in first.points),
        )
        for point in first.points:
            self.assertEqual(
                point.activity,
                sum(score for _, score in point.workload_breakdown),
            )
        self.assertEqual(
            first.total_activity,
            sum(score for _, score in first.workload_breakdown),
        )
        self.assertIn(first.dominant_cause, LAG_WORK_WEIGHTS)
        self.assertEqual(
            first.peak_tick_workload,
            (first.workload + first.ticks - 1) // first.ticks,
        )
        for point in first.points:
            self.assertEqual(
                point.peak_tick_workload,
                (point.workload + first.ticks - 1) // first.ticks,
            )
            self.assertEqual(
                point.average_tick_workload,
                point.workload / first.ticks,
            )
        generator_updates = sum(
            point.generator_updates for point in first.points
        )
        rotator_updates = sum(
            point.rotator_updates for point in first.points
        )
        mover_updates = sum(point.mover_updates for point in first.points)
        push_visits = sum(point.push_visits for point in first.points)
        self.assertGreater(generator_updates, 0)
        self.assertGreater(rotator_updates, 0)
        self.assertGreater(mover_updates, 0)
        self.assertGreater(push_visits, mover_updates)
        self.assertTrue(
            all(
                value % first.ticks == 0
                for point in first.points
                for value in (
                    point.generator_updates,
                    point.rotator_updates,
                    point.mover_updates,
                    point.push_visits,
                )
            )
        )
        mutation_events = sum(
            point.spawns + point.deletes + point.moves
            for point in first.points
        )
        self.assertGreater(mutation_events, 0)
        self.assertEqual(mutation_events, first.total_grid_mutations)
        self.assertEqual(mutation_events % first.ticks, 0)
        self.assertEqual(progress[0], (0.0, "Preparing lag heatmap"))
        self.assertEqual(
            progress[-1],
            (1.0, "Large-printer lag estimate ready"),
        )
        with self.assertRaises(FrozenInstanceError):
            first.approximate = False  # type: ignore[misc]

    def test_structural_lag_fallback_cancels_during_large_scan(self) -> None:
        width = 50
        snapshot = DrawingSnapshot(
            bounds=Bounds(0, 0, width - 1, width - 1),
            pixel_count=width * width,
            rows=tuple((y, tuple(range(width))) for y in range(width)),
        )
        simulator = PrinterPreviewSimulator(create_plan(snapshot, 2))
        before = simulator.snapshot()
        cancelled = threading.Event()

        def cancel_after_scan_starts(fraction: float, _message: str) -> None:
            if fraction > 0.0:
                cancelled.set()

        with patch(
            "cmmm_printer_studio.printer_preview."
            "MAX_EXACT_LAG_CELL_TICKS",
            0,
        ), self.assertRaises(PreviewCancelled):
            simulator.analyze_lag(
                84,
                cancel_event=cancelled,
                progress=cancel_after_scan_starts,
            )

        self.assertTrue(cancelled.is_set())
        self.assertEqual(simulator.snapshot(), before)

    def test_lag_heatmap_cancellation_never_mutates_source(self) -> None:
        simulator = PrinterPreviewSimulator(
            create_plan(snapshot_from_rows(["10101", "01110"]), 2)
        )
        simulator.step(4)
        before = simulator.snapshot()
        cancelled = threading.Event()

        def cancel_during_profile(fraction: float, _message: str) -> None:
            if fraction >= 0.2:
                cancelled.set()

        with self.assertRaises(PreviewCancelled):
            simulator.analyze_lag(
                100,
                cancel_event=cancelled,
                progress=cancel_during_profile,
            )
        self.assertEqual(simulator.snapshot(), before)

        cancelled.set()
        with self.assertRaises(PreviewCancelled):
            simulator.analyze_lag(1, cancel_event=cancelled)
        self.assertEqual(simulator.snapshot(), before)

    def test_lag_heatmap_spatial_buckets_have_a_hard_world_bound(self) -> None:
        snapshot = DrawingSnapshot(
            bounds=Bounds(0, 0, 999, 999),
            pixel_count=2,
            rows=((0, (0,)), (999, (999,))),
        )
        simulator = PrinterPreviewSimulator(create_plan(snapshot, 0))
        heatmap = simulator.analyze_lag(2, max_buckets=7)

        self.assertGreater(heatmap.bucket_size, 1)
        self.assertLessEqual(len(heatmap.points), 7)
        columns = (
            simulator.plan.world_width + heatmap.bucket_size - 1
        ) // heatmap.bucket_size
        rows = (
            simulator.plan.world_height + heatmap.bucket_size - 1
        ) // heatmap.bucket_size
        self.assertLessEqual(columns * rows, 7)
        self.assertTrue(
            all(
                point.x % heatmap.bucket_size == 0
                and point.y % heatmap.bucket_size == 0
                for point in heatmap.points
            )
        )

    def test_lag_heatmap_validates_arguments_before_cloning(self) -> None:
        simulator = PrinterPreviewSimulator(
            create_plan(snapshot_from_rows(["101", "010"]), 1)
        )
        before = simulator.snapshot()
        for ticks in (0, -1, True, 1.5, "4"):
            with self.subTest(ticks=ticks):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    simulator.analyze_lag(ticks)  # type: ignore[arg-type]
                self.assertEqual(simulator.snapshot(), before)
        for max_buckets in (0, -1, True, 1.5, "4"):
            with self.subTest(max_buckets=max_buckets):
                with self.assertRaisesRegex(ValueError, "positive integer"):
                    simulator.analyze_lag(
                        1,
                        max_buckets=max_buckets,  # type: ignore[arg-type]
                    )
                self.assertEqual(simulator.snapshot(), before)
        for warmup_ticks in (-1, True, 1.5, "4"):
            with self.subTest(warmup_ticks=warmup_ticks):
                with self.assertRaisesRegex(
                    ValueError,
                    "non-negative integer",
                ):
                    simulator.analyze_lag(
                        1,
                        warmup_ticks=warmup_ticks,  # type: ignore[arg-type]
                    )
                self.assertEqual(simulator.snapshot(), before)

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
