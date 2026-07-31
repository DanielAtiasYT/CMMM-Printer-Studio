from __future__ import annotations

import hashlib
import random
import threading
import unittest

from test_support import ExactCmmmSimulation, SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.model import Bounds, DrawingSnapshot
from cmmm_printer_studio.printer import (
    GenerationCancelled,
    create_plan,
    decode_base74,
    decode_v3,
    encode_base74,
    encode_sparse_v3,
    generate_level,
)


CREATURE_ROWS = (
    ".###......................#.......................#..",
    "#...#.#.##...###...###....#...#...#.#.##...###....#..",
    "#.....##..#.#...#.....#.#####.#...#.##..#.#...#...#..",
    "#.....#.....#####..####...#...#...#.#.....#####...#..",
    "#...#.#.....#.....#...#...#...#..##.#.....#..........",
    ".###..#......####..####....##..##.#.#......####...#..",
)
CREATURE_GOLDEN_SHA256 = (
    "691580254BF20A80C71916A6AFF637B98FBF35DA31A016703512DEC14081ABE2"
)


def snapshot_from_rows(
    rows: tuple[str, ...] | list[str],
    *,
    min_x: int = 0,
    min_y: int = 0,
) -> DrawingSnapshot:
    if not rows or not rows[0]:
        raise ValueError("test snapshots need positive dimensions")
    width = len(rows[0])
    if any(len(row) != width for row in rows):
        raise ValueError("rows have unequal widths")
    sparse_rows = tuple(
        (y, tuple(x for x, value in enumerate(row) if value in {"1", "#"}))
        for y, row in enumerate(rows)
        if any(value in {"1", "#"} for value in row)
    )
    return DrawingSnapshot(
        bounds=Bounds(
            min_x,
            min_y,
            min_x + width - 1,
            min_y + len(rows) - 1,
        ),
        pixel_count=sum(len(xs) for _, xs in sparse_rows),
        rows=sparse_rows,
    )


def deterministic_rows(
    height: int,
    period: int,
    randomizer: random.Random,
    case_number: int,
) -> list[str]:
    rows = []
    for row in range(height):
        bits = [
            "1" if randomizer.random() < 0.37 else "0"
            for _ in range(period)
        ]
        bits[(3 * row + case_number) % period] = "1"
        if period > 1:
            bits[(5 * row + case_number + 1) % period] = "0"
        rows.append("".join(bits))
    return rows


class PrinterPlanningTests(unittest.TestCase):
    def test_minimum_even_storage_period(self) -> None:
        expected = {
            1: (4, 4),
            2: (2, 4),
            3: (2, 6),
            4: (1, 4),
            5: (2, 10),
            8: (1, 8),
        }
        for period, (copies, storage_period) in expected.items():
            with self.subTest(period=period):
                snapshot = snapshot_from_rows(["1" + "0" * (period - 1)])
                plan = create_plan(snapshot, 0)
                self.assertEqual(plan.logical_period, period)
                self.assertEqual(plan.storage_copies, copies)
                self.assertEqual(plan.storage_period, storage_period)
                self.assertEqual(plan.side_capacity, storage_period // 2)

    def test_stats_and_geometry_are_derived_from_exact_plan(self) -> None:
        rows = ["10101", "01010", "11100"]
        plan = create_plan(snapshot_from_rows(rows), reset_blocks=2)
        height = len(rows)
        self.assertEqual(plan.logical_period, 7)
        self.assertEqual(plan.storage_copies, 2)
        self.assertEqual(plan.storage_period, 14)
        self.assertEqual(plan.pile_count, height)
        self.assertEqual(plan.pillar_count, height)
        self.assertEqual(plan.decoder_stages, 3)
        self.assertEqual(plan.world_width, 2 * 14 + 7 * height + 26)
        self.assertEqual(plan.world_height, 14 // 2 + 3 * height + 69)
        self.assertEqual(plan.machine_bounds_width, 14 + 7 * height + 3)
        self.assertEqual(plan.machine_bounds_height, 14 // 2 + 3 * height)
        expected_loaded = [6, 4, 6]
        self.assertEqual(
            [pile.total_loaded for pile in plan.piles],
            expected_loaded,
        )
        for pile, loaded in zip(plan.piles, expected_loaded):
            self.assertEqual(pile.left_capacity, 7)
            self.assertEqual(pile.right_capacity, 7)
            self.assertEqual(pile.total_capacity, 14)
            self.assertEqual(
                pile.left_loaded + pile.right_loaded,
                loaded,
            )
        self.assertEqual(plan.loaded_storage_blocks, sum(expected_loaded))
        self.assertEqual(
            plan.fixed_machine_cells,
            height * height + 14 * height - 4,
        )
        self.assertEqual(
            plan.total_machine_cells,
            plan.fixed_machine_cells + sum(expected_loaded),
        )
        self.assertEqual(plan.first_complete_tick, 7 + 7 * height - 6)

    def test_exact_oversize_boundary(self) -> None:
        exactly_1000 = create_plan(
            snapshot_from_rows(["1" + "0" * 479] * 2),
            0,
        )
        self.assertEqual(exactly_1000.world_width, 1000)
        self.assertFalse(exactly_1000.oversized)

        width_1001 = create_plan(
            snapshot_from_rows(["1" + "0" * 483]),
            0,
        )
        self.assertEqual(width_1001.world_width, 1001)
        self.assertTrue(width_1001.oversized)

    def test_translation_and_insertion_order_do_not_change_output(self) -> None:
        rows = ["10001", "00100", "01110"]
        origin = snapshot_from_rows(rows)
        translated = snapshot_from_rows(rows, min_x=-50_000, min_y=88_000)
        origin_plan = create_plan(origin, 3)
        translated_plan = create_plan(translated, 3)
        self.assertEqual(origin_plan.fingerprint, translated_plan.fingerprint)
        self.assertEqual(
            generate_level(origin_plan).code,
            generate_level(translated_plan).code,
        )


class V3CodecTests(unittest.TestCase):
    def test_base74_boundaries(self) -> None:
        for value in (0, 1, 72, 73, 74, 75, 5_475, 5_476, 1_000_000):
            with self.subTest(value=value):
                self.assertEqual(
                    decode_base74(encode_base74(value)),
                    value,
                )
        with self.assertRaises(ValueError):
            encode_base74(-1)

    def test_sparse_v3_roundtrip_at_run_boundaries(self) -> None:
        for width in (1, 2, 73, 74, 75, 5_475, 5_476):
            cells = {0: 0}
            if width > 1:
                cells[width - 1] = 71
            with self.subTest(width=width):
                code = encode_sparse_v3(width, 1, cells)
                decoded_width, decoded_height, values = decode_v3(code)
                self.assertEqual((decoded_width, decoded_height), (width, 1))
                self.assertEqual(values[0], 0)
                self.assertEqual(values[-1], 71 if width > 1 else 0)
                self.assertEqual(
                    sum(value < 72 for value in values),
                    len(cells),
                )

    def test_sparse_encoder_stays_compact_for_large_empty_span(self) -> None:
        code = encode_sparse_v3(
            1_000_000_000,
            1,
            {0: 0, 999_999_999: 2},
        )
        self.assertTrue(code.startswith("V3;"))
        self.assertLess(len(code), 100)

    def test_sparse_encoder_validates_dimensions_positions_and_values(self) -> None:
        for width, height, cells in (
            (0, 1, {}),
            (1, 0, {}),
            (1, 1, {-1: 0}),
            (1, 1, {1: 0}),
            (1, 1, {0: -1}),
            (1, 1, {0: 72}),
        ):
            with self.subTest(width=width, height=height, cells=cells):
                with self.assertRaises(ValueError):
                    encode_sparse_v3(width, height, cells)


class PrinterGenerationTests(unittest.TestCase):
    def test_creature_golden_level_is_byte_exact(self) -> None:
        snapshot = snapshot_from_rows(CREATURE_ROWS)
        plan = create_plan(snapshot, reset_blocks=13)
        generated = generate_level(plan)
        self.assertEqual((plan.world_width, plan.world_height), (200, 120))
        self.assertEqual(plan.logical_period, 66)
        self.assertEqual(plan.storage_period, 66)
        self.assertEqual(plan.output_start_x, 121)
        self.assertEqual(plan.output_first_y, 75)
        self.assertEqual(plan.first_complete_tick, 102)
        self.assertEqual(plan.total_machine_cells, 218)
        self.assertEqual(
            [pile.total_loaded for pile in plan.piles],
            [5, 21, 20, 21, 12, 23],
        )
        self.assertEqual(generated.occupied_cells, 218)
        self.assertEqual(generated.code_characters, 1_112)
        self.assertEqual(generated.sha256, CREATURE_GOLDEN_SHA256)
        self.assertEqual(
            hashlib.sha256(generated.code.encode("utf-8")).hexdigest().upper(),
            CREATURE_GOLDEN_SHA256,
        )
        width, height, values = decode_v3(generated.code)
        self.assertEqual((width, height), (200, 120))
        self.assertEqual(sum(value < 72 for value in values), 218)

        expected = [
            row.replace(".", "0").replace("#", "1") + "0" * 13
            for row in CREATURE_ROWS
        ][::-1]
        simulation = ExactCmmmSimulation(values, width, height)
        checkpoints = {
            plan.first_complete_tick,
            plan.first_complete_tick + plan.logical_period,
        }
        for tick in range(1, max(checkpoints) + 1):
            simulation.step()
            if tick in checkpoints:
                actual = [
                    simulation.mover_row(
                        plan.output_first_y + row,
                        plan.output_start_x,
                        plan.output_start_x + plan.logical_period,
                    )
                    for row in range(plan.pile_count)
                ]
                self.assertEqual(actual, expected)

    def test_cancel_and_progress_callback(self) -> None:
        plan = create_plan(snapshot_from_rows(["101", "010"]), 2)
        cancelled = threading.Event()
        cancelled.set()
        with self.assertRaises(GenerationCancelled):
            generate_level(plan, cancel_event=cancelled)

        progress: list[tuple[float, str]] = []
        generate_level(plan, progress=lambda value, text: progress.append((value, text)))
        self.assertTrue(progress)
        self.assertEqual(progress[-1], (1.0, "Printer code ready"))
        self.assertTrue(all(0 <= value <= 1 for value, _ in progress))
        self.assertEqual(
            [value for value, _ in progress],
            sorted(value for value, _ in progress),
        )

    def test_129_seeded_exact_simulator_cases(self) -> None:
        randomizer = random.Random(0xC0DE)
        cases: list[tuple[int, int]] = []
        for height in (1, 2, 3, 4, 5, 6, 7, 8, 12, 20):
            for period in (1, 2, 3, 4, 5, 7, 8, 11, 16, 21, 24, 33, 40):
                if height * period > 500 and (height, period) != (20, 40):
                    continue
                cases.append((height, period))
        self.assertEqual(len(cases), 129)

        for case_number, (height, period) in enumerate(cases):
            rows = deterministic_rows(
                height,
                period,
                randomizer,
                case_number,
            )
            with self.subTest(height=height, period=period):
                plan = create_plan(snapshot_from_rows(rows), 0)
                generated = generate_level(plan)
                width, decoded_height, values = decode_v3(generated.code)
                self.assertEqual(
                    (width, decoded_height),
                    (plan.world_width, plan.world_height),
                )
                self.assertEqual(
                    sum(value < 72 for value in values),
                    plan.total_machine_cells,
                )
                self.assertEqual(
                    generated.occupied_cells,
                    plan.total_machine_cells,
                )

                for row, pile in zip(rows, plan.piles):
                    self.assertEqual(
                        pile.total_loaded,
                        row.count("1") * plan.storage_copies,
                    )
                    self.assertEqual(
                        pile.left_loaded + pile.right_loaded,
                        pile.total_loaded,
                    )
                    self.assertEqual(
                        pile.left_capacity + pile.right_capacity,
                        plan.storage_period,
                    )

                expected = rows[::-1]
                simulation = ExactCmmmSimulation(values, width, decoded_height)
                original_topology = simulation.fixed_topology()
                checkpoints = {
                    plan.first_complete_tick + multiple * period
                    for multiple in range(4)
                }
                for tick in range(1, max(checkpoints) + 1):
                    simulation.step()
                    self.assertEqual(
                        simulation.fixed_topology(),
                        original_topology,
                        f"fixed topology changed at tick {tick}",
                    )
                    if tick in checkpoints:
                        actual = [
                            simulation.mover_row(
                                plan.output_first_y + row,
                                plan.output_start_x,
                                plan.output_start_x + period,
                            )
                            for row in range(height)
                        ]
                        self.assertEqual(
                            actual,
                            expected,
                            f"incorrect raster at tick {tick}",
                        )


if __name__ == "__main__":
    unittest.main()
