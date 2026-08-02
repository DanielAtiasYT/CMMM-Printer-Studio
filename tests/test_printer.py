from __future__ import annotations

import hashlib
import random
import threading
import unittest

from test_support import ExactCmmmSimulation, SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.model import Bounds, DrawingSnapshot
from cmmm_printer_studio.printer import (
    DEFAULT_PRINTER_DESIGN,
    GeneratedLevel,
    GenerationCancelled,
    PRINTER_DESIGN_LESS_LAGGY_LARGER,
    PRINTER_DESIGN_SMALLER_LAGGIER,
    PRINTER_OPTIMIZATION_COMPACT,
    PRINTER_OPTIMIZATION_FULL,
    PRINTER_OPTIMIZATION_LEGACY,
    PrinterPlan,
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
    "F3B8B3A1EE180EABCD1287093F49688C93EA00011E354043CA34EDE8CABB7F43"
)
CREATURE_LEGACY_SHA256 = (
    "691580254BF20A80C71916A6AFF637B98FBF35DA31A016703512DEC14081ABE2"
)
LESS_LAGGY_REFERENCE_CODE = (
    "V3;1q;1q;{(0(X7)k(1a(1c)yG)0b(1q)?(1a)iS)tbi(1c)U(1a)u2{6)0by"
    "(1q)U(1a)u2)Fn)0J(1a).g(1q)y(2l)&(1p)x)0-(1p(1X)(ag)c(93)T(1p)"
    "wk(6T)f(1E)QQ)ww){cS(1E)=(cb)x(1E)u(e$(1b)(1E)e(hF(2k)(kj(1F)"
    "(0(SJ);;;0"
)
LESS_LAGGY_REFERENCE_GENERATED_SHA256 = (
    "F53D61393C67C314314B52CACA8ABD3A5A38A3A32A8D1311C350C27CEC7082DB"
)
SMALLER_LAGGIER_SPARSE_SHA256 = (
    "2DC308AE41BAE5523F77FB559DC78E16B168476AA6C6556275F1F48352160C82"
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
        self.assertEqual(plan.optimization_mode, PRINTER_OPTIMIZATION_FULL)
        self.assertEqual(plan.structure_rows, (0, 1, 2))
        self.assertEqual(plan.skipped_structure_count, 0)
        self.assertTrue(plan.uses_compact_bottom)
        self.assertTrue(plan.prunes_empty_structures)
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
            height * height + 10 * height,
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

    def test_large_sparse_plan_deletes_every_unused_structure(self) -> None:
        rows = ["1", *("0" for _ in range(998)), "1"]
        snapshot = snapshot_from_rows(rows)
        full = create_plan(snapshot, 0)
        compact = create_plan(
            snapshot,
            0,
            optimization_mode=PRINTER_OPTIMIZATION_COMPACT,
        )

        self.assertEqual(full.structure_rows, (0, 999))
        self.assertEqual(full.pile_count, 2)
        self.assertEqual(full.skipped_structure_count, 998)
        self.assertEqual(full.route_row_count, 2)
        self.assertEqual(full.merged_structure_gap_count, 998)
        self.assertEqual(full.decoder_stages, 1)
        self.assertEqual(full.saved_alignment_stages, 998)
        self.assertEqual(full.saved_world_columns, 6_986)
        self.assertEqual(full.saved_world_rows, 1_996)
        self.assertEqual(full.fixed_machine_cells, 24)
        self.assertEqual(compact.pile_count, 1_000)
        self.assertEqual(compact.route_row_count, 1_000)
        self.assertEqual(compact.decoder_stages, 499_500)
        self.assertEqual(compact.fixed_machine_cells, 1_010_000)
        self.assertLess(
            full.fixed_machine_cells,
            compact.fixed_machine_cells // 40_000,
        )

    def test_gap_compaction_requires_a_boolean_setting(self) -> None:
        snapshot = snapshot_from_rows(["1", "0", "1"])
        with self.assertRaisesRegex(ValueError, "must be on or off"):
            create_plan(
                snapshot,
                0,
                merge_empty_structure_gaps="yes",  # type: ignore[arg-type]
            )

    def test_unknown_printer_design_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "Unsupported printer design"):
            create_plan(
                snapshot_from_rows(["1"]),
                0,
                printer_design="medium_sized_maybe_laggy",
            )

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
    def _assert_plan_repeats_rows(
        self,
        plan: PrinterPlan,
        rows: list[str],
        reset_blocks: int,
        *,
        periods: int = 3,
    ) -> GeneratedLevel:
        generated = generate_level(plan)
        width, height, values = decode_v3(generated.code)
        self.assertEqual(
            (width, height),
            (plan.world_width, plan.world_height),
        )
        self.assertEqual(
            sum(value < 72 for value in values),
            plan.total_machine_cells,
        )
        self.assertEqual(generated.occupied_cells, plan.total_machine_cells)

        expected = [row + "0" * reset_blocks for row in rows][::-1]
        simulation = ExactCmmmSimulation(values, width, height)
        original_topology = simulation.fixed_topology()
        checkpoints = {
            plan.first_complete_tick + multiple * plan.logical_period
            for multiple in range(periods)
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
                        plan.output_start_x + plan.logical_period,
                    )
                    for row in range(plan.drawing_height)
                ]
                self.assertEqual(
                    actual,
                    expected,
                    f"incorrect raster at tick {tick}",
                )
        return generated

    def test_smaller_laggier_default_is_byte_exact_when_explicit(self) -> None:
        rows = ["10001", "00000", "00100", "00000", "01110"]
        snapshot = snapshot_from_rows(rows)
        implicit = create_plan(snapshot, 3)
        explicit = create_plan(
            snapshot,
            3,
            printer_design=PRINTER_DESIGN_SMALLER_LAGGIER,
        )

        self.assertEqual(
            DEFAULT_PRINTER_DESIGN,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        self.assertEqual(implicit, explicit)
        self.assertEqual(
            implicit.printer_design,
            PRINTER_DESIGN_SMALLER_LAGGIER,
        )
        implicit_level = generate_level(implicit)
        explicit_level = generate_level(explicit)
        self.assertEqual(implicit_level.code, explicit_level.code)
        self.assertEqual(
            implicit_level.sha256,
            SMALLER_LAGGIER_SPARSE_SHA256,
        )
        self.assertEqual(implicit_level.code_characters, 191)
        self.assertEqual(
            (implicit.world_width, implicit.world_height),
            (63, 84),
        )
        self.assertEqual(implicit.total_machine_cells, 45)

    def test_less_laggy_12_by_6_exactly_reproduces_reference_cells(
        self,
    ) -> None:
        rows = ["1" * 12] * 6
        plan = create_plan(
            snapshot_from_rows(rows),
            0,
            printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
        )
        generated = generate_level(plan)
        actual = decode_v3(generated.code)
        reference = decode_v3(LESS_LAGGY_REFERENCE_CODE)

        self.assertEqual(len(LESS_LAGGY_REFERENCE_CODE), 194)
        self.assertEqual(actual, reference)
        self.assertEqual(actual[:2], (100, 100))
        self.assertEqual(
            plan.printer_design,
            PRINTER_DESIGN_LESS_LAGGY_LARGER,
        )
        self.assertEqual(plan.structure_slots, (2, 1, 0, 0, 1, 2))
        self.assertEqual(plan.logical_period, 12)
        self.assertEqual(plan.storage_period, 24)
        self.assertEqual(plan.decoder_stages, 0)
        self.assertEqual(plan.first_complete_tick, 42)
        self.assertEqual(plan.loaded_storage_blocks, 144)
        self.assertEqual(plan.fixed_machine_cells, 60)
        self.assertEqual(plan.total_machine_cells, 204)
        self.assertEqual(generated.occupied_cells, 204)
        self.assertEqual(generated.code_characters, 340)
        self.assertEqual(
            generated.sha256,
            LESS_LAGGY_REFERENCE_GENERATED_SHA256,
        )

    def test_less_laggy_all_optimization_modes_print_sparse_rows(self) -> None:
        rows = ["10001", "00000", "00100", "00000", "01110"]
        snapshot = snapshot_from_rows(rows)
        cases = (
            (
                PRINTER_OPTIMIZATION_FULL,
                True,
                (0, 2, 4),
                (0, 0, 1),
                3,
                30,
                42,
            ),
            (
                PRINTER_OPTIMIZATION_FULL,
                False,
                (0, 2, 4),
                (1, 0, 2),
                5,
                30,
                42,
            ),
            (
                PRINTER_OPTIMIZATION_COMPACT,
                True,
                (0, 1, 2, 3, 4),
                (1, 0, 0, 1, 2),
                5,
                50,
                62,
            ),
            (
                PRINTER_OPTIMIZATION_LEGACY,
                True,
                (0, 1, 2, 3, 4),
                (1, 0, 0, 1, 2),
                5,
                50,
                62,
            ),
        )
        fingerprints: set[str] = set()
        for (
            optimization,
            merge_gaps,
            structure_rows,
            structure_slots,
            route_rows,
            fixed_cells,
            total_cells,
        ) in cases:
            with self.subTest(
                optimization=optimization,
                merge_gaps=merge_gaps,
            ):
                plan = create_plan(
                    snapshot,
                    3,
                    printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
                    optimization_mode=optimization,
                    merge_empty_structure_gaps=merge_gaps,
                )
                self.assertEqual(plan.structure_rows, structure_rows)
                self.assertEqual(plan.structure_slots, structure_slots)
                self.assertEqual(plan.route_row_count, route_rows)
                self.assertEqual(plan.decoder_stages, 0)
                self.assertEqual(plan.fixed_machine_cells, fixed_cells)
                self.assertEqual(plan.loaded_storage_blocks, 12)
                self.assertEqual(plan.total_machine_cells, total_cells)
                fingerprints.add(plan.fingerprint)
                self._assert_plan_repeats_rows(plan, rows, 3)

        self.assertEqual(len(fingerprints), len(cases))

        short_snapshot = snapshot_from_rows(["101", "000", "010"])
        for optimization, expected_copies in (
            (PRINTER_OPTIMIZATION_FULL, 1),
            (PRINTER_OPTIMIZATION_COMPACT, 1),
            (PRINTER_OPTIMIZATION_LEGACY, 2),
        ):
            with self.subTest(short_period_optimization=optimization):
                plan = create_plan(
                    short_snapshot,
                    0,
                    printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
                    optimization_mode=optimization,
                )
                self.assertEqual(plan.storage_copies, expected_copies)
                self.assertEqual(
                    plan.storage_period,
                    2 * plan.logical_period * expected_copies,
                )
                self._assert_plan_repeats_rows(
                    plan,
                    ["101", "000", "010"],
                    0,
                )

    def test_less_laggy_gap_merge_compacts_wide_sparse_machine(self) -> None:
        rows = [
            "1" + "0" * 23,
            *("0" * 24 for _ in range(3)),
            "0" * 12 + "1" + "0" * 11,
            *("0" * 24 for _ in range(3)),
            "0" * 23 + "1",
        ]
        snapshot = snapshot_from_rows(rows)
        merged = create_plan(
            snapshot,
            0,
            printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
        )
        spaced = create_plan(
            snapshot,
            0,
            printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
            merge_empty_structure_gaps=False,
        )

        self.assertEqual(merged.structure_rows, (0, 4, 8))
        self.assertEqual(merged.structure_slots, (0, 0, 1))
        self.assertEqual(spaced.structure_slots, (3, 0, 4))
        self.assertEqual(merged.route_row_count, 3)
        self.assertEqual(spaced.route_row_count, 9)
        self.assertEqual(merged.world_width, 102)
        self.assertEqual(spaced.world_width, 183)
        self.assertLess(merged.first_complete_tick, spaced.first_complete_tick)
        self.assertLess(merged.world_width, spaced.world_width)
        self.assertEqual(merged.total_machine_cells, spaced.total_machine_cells)
        self._assert_plan_repeats_rows(merged, rows, 0)
        self._assert_plan_repeats_rows(spaced, rows, 0)

    def test_less_laggy_asymmetric_odd_even_periods_and_heights(self) -> None:
        cases = (
            (1, 1, 0),
            (2, 1, 1),
            (3, 2, 1),
            (4, 3, 1),
            (5, 4, 1),
            (6, 5, 2),
            (7, 6, 2),
            (8, 8, 3),
        )
        randomizer = random.Random(0x1E55A66)
        for case_number, (height, width, reset) in enumerate(cases):
            rows = deterministic_rows(
                height,
                width,
                randomizer,
                case_number + 17,
            )
            with self.subTest(
                height=height,
                width=width,
                reset=reset,
            ):
                plan = create_plan(
                    snapshot_from_rows(rows),
                    reset,
                    printer_design=PRINTER_DESIGN_LESS_LAGGY_LARGER,
                )
                expected_copies = 2 if plan.logical_period == 1 else 1
                self.assertEqual(plan.storage_copies, expected_copies)
                self.assertEqual(plan.decoder_stages, 0)
                for pile in plan.piles:
                    self.assertEqual(
                        pile.total_loaded,
                        rows[pile.source_row].count("1")
                        * 2
                        * expected_copies,
                    )
                self._assert_plan_repeats_rows(plan, rows, reset)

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
        self.assertEqual(plan.total_machine_cells, 198)
        self.assertEqual(
            [pile.total_loaded for pile in plan.piles],
            [5, 21, 20, 21, 12, 23],
        )
        self.assertEqual(generated.occupied_cells, 198)
        self.assertEqual(generated.code_characters, 1_026)
        self.assertEqual(generated.sha256, CREATURE_GOLDEN_SHA256)
        self.assertEqual(
            hashlib.sha256(generated.code.encode("utf-8")).hexdigest().upper(),
            CREATURE_GOLDEN_SHA256,
        )
        width, height, values = decode_v3(generated.code)
        self.assertEqual((width, height), (200, 120))
        self.assertEqual(sum(value < 72 for value in values), 198)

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
                    for row in range(plan.drawing_height)
                ]
                self.assertEqual(actual, expected)

    def test_legacy_mode_keeps_the_original_byte_exact_printer(self) -> None:
        plan = create_plan(
            snapshot_from_rows(CREATURE_ROWS),
            reset_blocks=13,
            optimization_mode=PRINTER_OPTIMIZATION_LEGACY,
        )
        generated = generate_level(plan)

        self.assertFalse(plan.uses_compact_bottom)
        self.assertFalse(plan.prunes_empty_structures)
        self.assertEqual(plan.fixed_machine_cells, 116)
        self.assertEqual(plan.total_machine_cells, 218)
        self.assertEqual(generated.occupied_cells, 218)
        self.assertEqual(generated.code_characters, 1_112)
        self.assertEqual(generated.sha256, CREATURE_LEGACY_SHA256)

    def test_compact_bottom_removes_the_four_old_tail_cells(self) -> None:
        snapshot = snapshot_from_rows(["1", "1"])
        compact = create_plan(
            snapshot,
            3,
            optimization_mode=PRINTER_OPTIMIZATION_COMPACT,
        )
        legacy = create_plan(
            snapshot,
            3,
            optimization_mode=PRINTER_OPTIMIZATION_LEGACY,
        )
        compact_width, _, compact_values = decode_v3(
            generate_level(compact).code
        )
        legacy_width, _, legacy_values = decode_v3(
            generate_level(legacy).code
        )

        left = compact.tape_x
        top = compact.bottom_y - compact.side_capacity
        old_tail = (
            (left - 1, top - 3, 38),
            (left + 1, top - 3, 36),
            (left, top - 2, 38),
            (left + 2, top - 2, 52),
        )
        for x, y, legacy_value in old_tail:
            with self.subTest(x=x, y=y):
                self.assertEqual(
                    compact_values[y * compact_width + x],
                    72,
                )
                self.assertEqual(
                    legacy_values[y * legacy_width + x],
                    legacy_value,
                )

    def test_full_mode_prunes_only_whole_empty_structures(self) -> None:
        rows = ["10001", "00000", "00100", "00000", "01110"]
        snapshot = snapshot_from_rows(rows)
        full = create_plan(snapshot, 3)
        compact = create_plan(
            snapshot,
            3,
            optimization_mode=PRINTER_OPTIMIZATION_COMPACT,
        )
        legacy = create_plan(
            snapshot,
            3,
            optimization_mode=PRINTER_OPTIMIZATION_LEGACY,
        )

        self.assertEqual(full.structure_rows, (0, 2, 4))
        self.assertEqual(full.pile_count, 3)
        self.assertEqual(full.skipped_structure_count, 2)
        self.assertTrue(full.compacts_structure_gaps)
        self.assertEqual(full.route_row_count, 3)
        self.assertEqual(full.merged_structure_gap_count, 2)
        self.assertEqual(full.decoder_stages, 3)
        self.assertEqual(full.saved_alignment_stages, 3)
        self.assertEqual(full.fixed_machine_cells, 39)
        self.assertEqual(full.total_machine_cells, 45)
        self.assertEqual(compact.pile_count, 5)
        self.assertEqual(compact.fixed_machine_cells, 75)
        self.assertEqual(compact.total_machine_cells, 81)
        self.assertEqual(legacy.fixed_machine_cells, 91)
        self.assertEqual(legacy.total_machine_cells, 97)

        generated = generate_level(full)
        width, height, values = decode_v3(generated.code)
        self.assertEqual(generated.occupied_cells, full.total_machine_cells)
        self.assertLess(
            generated.code_characters,
            generate_level(compact).code_characters,
        )

        active_row = 2
        active_slot = full.structure_rows.index(active_row)
        active_stages = full.route_row_count - 1 - active_slot
        active_left = full.tape_x + 5 * active_slot
        active_bottom = (
            full.output_first_y
            + full.drawing_height
            - 1
            - active_row
            + 2 * active_stages
        )
        active_top = active_bottom - full.side_capacity
        self.assertEqual(values[(active_top - 1) * width + active_left], 16)

        active_decoder_x = active_left + 5 + 6 * active_stages
        active_decoder_y = active_bottom - 1
        self.assertEqual(
            values[active_decoder_y * width + active_decoder_x],
            18,
        )

        skipped_row = 1
        skipped_output_row = full.drawing_height - 1 - skipped_row
        active_output_row = full.drawing_height - 1 - active_row
        self.assertEqual(
            values[
                (full.output_first_y + skipped_output_row) * width
                + full.sink_x
            ],
            72,
        )
        self.assertEqual(
            values[
                (full.output_first_y + active_output_row) * width
                + full.sink_x
            ],
            16,
        )

        expected = [row + "000" for row in rows][::-1]
        simulation = ExactCmmmSimulation(values, width, height)
        checkpoints = {
            full.first_complete_tick,
            full.first_complete_tick + full.logical_period,
        }
        for tick in range(1, max(checkpoints) + 1):
            simulation.step()
            if tick in checkpoints:
                actual = [
                    simulation.mover_row(
                        full.output_first_y + row,
                        full.output_start_x,
                        full.output_start_x + full.logical_period,
                    )
                    for row in range(full.drawing_height)
                ]
                self.assertEqual(actual, expected)

    def test_disabling_gap_compaction_preserves_the_previous_full_layout(
        self,
    ) -> None:
        rows = ["10001", "00000", "00100", "00000", "01110"]
        snapshot = snapshot_from_rows(rows)
        merged = create_plan(snapshot, 3)
        spaced = create_plan(
            snapshot,
            3,
            merge_empty_structure_gaps=False,
        )

        self.assertTrue(merged.compacts_structure_gaps)
        self.assertFalse(spaced.compacts_structure_gaps)
        self.assertEqual(spaced.route_row_count, 5)
        self.assertEqual(spaced.decoder_stages, 6)
        self.assertEqual(spaced.fixed_machine_cells, 45)
        self.assertEqual(spaced.total_machine_cells, 51)
        self.assertEqual((spaced.world_width, spaced.world_height), (77, 88))
        self.assertEqual(spaced.first_complete_tick, 37)
        spaced_level = generate_level(spaced)
        self.assertEqual(
            spaced_level.sha256,
            "CA0A03C6B2FAC44323C6B97252AA1D34FA62F033BE8CCDFE1D889CD3FC6E520D",
        )

        merged_level = generate_level(merged)
        self.assertLess(merged.world_width, spaced.world_width)
        self.assertLess(merged.world_height, spaced.world_height)
        self.assertLess(merged.decoder_stages, spaced.decoder_stages)
        self.assertLess(
            merged_level.code_characters,
            spaced_level.code_characters,
        )
        self.assertNotEqual(merged.fingerprint, spaced.fingerprint)

        expected = [row + "000" for row in rows][::-1]
        for plan, generated in ((merged, merged_level), (spaced, spaced_level)):
            width, height, values = decode_v3(generated.code)
            simulation = ExactCmmmSimulation(values, width, height)
            topology = simulation.fixed_topology()
            checkpoints = {
                plan.first_complete_tick + multiple * plan.logical_period
                for multiple in range(3)
            }
            for tick in range(1, max(checkpoints) + 1):
                simulation.step()
                self.assertEqual(simulation.fixed_topology(), topology)
                if tick in checkpoints:
                    actual = [
                        simulation.mover_row(
                            plan.output_first_y + row,
                            plan.output_start_x,
                            plan.output_start_x + plan.logical_period,
                        )
                        for row in range(plan.drawing_height)
                    ]
                    self.assertEqual(actual, expected)

    def test_gap_compaction_prevents_extreme_live_mover_paths(self) -> None:
        height = 30
        snapshot = snapshot_from_rows(
            ["1", *("0" for _ in range(height - 2)), "1"]
        )
        merged = create_plan(snapshot, 0)
        spaced = create_plan(
            snapshot,
            0,
            merge_empty_structure_gaps=False,
        )

        self.assertEqual((merged.world_width, merged.world_height), (48, 105))
        self.assertEqual((spaced.world_width, spaced.world_height), (244, 161))
        self.assertEqual(merged.decoder_stages, 1)
        self.assertEqual(spaced.decoder_stages, 29)

        peak_live_movers: dict[bool, int] = {}
        for merge_enabled, plan in ((True, merged), (False, spaced)):
            generated = generate_level(plan)
            width, decoded_height, values = decode_v3(generated.code)
            simulation = ExactCmmmSimulation(values, width, decoded_height)
            peak = 0
            final_tick = (
                plan.first_complete_tick + 2 * plan.logical_period
            )
            for _tick in range(1, final_tick + 1):
                simulation.step()
                peak = max(
                    peak,
                    sum(
                        1
                        for cell in simulation.cells
                        if not cell.deleted and cell.cell_type == 3
                    ),
                )
            peak_live_movers[merge_enabled] = peak

        self.assertEqual(peak_live_movers[True], 27)
        self.assertEqual(peak_live_movers[False], 279)
        self.assertLess(
            peak_live_movers[True] * 8,
            peak_live_movers[False],
        )

    def test_cancel_and_progress_callback(self) -> None:
        for design, expected_message in (
            (PRINTER_DESIGN_SMALLER_LAGGIER, "storage piles"),
            (PRINTER_DESIGN_LESS_LAGGY_LARGER, "horizontal storage loops"),
        ):
            with self.subTest(design=design):
                plan = create_plan(
                    snapshot_from_rows(["101", "010"]),
                    2,
                    printer_design=design,
                )
                cancelled = threading.Event()
                cancelled.set()
                with self.assertRaises(GenerationCancelled):
                    generate_level(plan, cancel_event=cancelled)

                progress: list[tuple[float, str]] = []
                generate_level(
                    plan,
                    progress=lambda value, text: progress.append(
                        (value, text)
                    ),
                )
                self.assertTrue(progress)
                self.assertIn(expected_message, progress[0][1])
                self.assertEqual(progress[-1], (1.0, "Printer code ready"))
                self.assertTrue(
                    all(0 <= value <= 1 for value, _ in progress)
                )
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

                expected_structure_rows = tuple(
                    row_number
                    for row_number, row in enumerate(rows)
                    if "1" in row
                )
                self.assertEqual(
                    plan.structure_rows,
                    expected_structure_rows,
                )
                self.assertEqual(plan.pile_count, len(expected_structure_rows))
                for pile in plan.piles:
                    row = rows[pile.source_row]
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

    def test_96_seeded_sparse_row_pruning_cases(self) -> None:
        randomizer = random.Random(0x5A85E)
        pruned_cases = 0
        for case_number in range(96):
            height = randomizer.choice((2, 3, 4, 5, 6, 8, 10, 12))
            period = randomizer.choice((1, 2, 3, 5, 8, 13, 21))
            reset = randomizer.randrange(5)
            rows: list[str] = []
            for row_number in range(height):
                should_be_empty = (
                    row_number not in (0, height - 1)
                    and randomizer.random() < 0.48
                )
                if should_be_empty:
                    rows.append("0" * period)
                    continue
                bits = [
                    "1" if randomizer.random() < 0.34 else "0"
                    for _ in range(period)
                ]
                bits[(row_number * 5 + case_number) % period] = "1"
                rows.append("".join(bits))

            expected_structure_rows = tuple(
                row_number
                for row_number, row in enumerate(rows)
                if "1" in row
            )
            if len(expected_structure_rows) < height:
                pruned_cases += 1

            with self.subTest(
                case=case_number,
                height=height,
                period=period,
                reset=reset,
            ):
                plan = create_plan(snapshot_from_rows(rows), reset)
                self.assertEqual(plan.structure_rows, expected_structure_rows)
                self.assertEqual(
                    plan.skipped_structure_count,
                    height - len(expected_structure_rows),
                )
                generated = generate_level(plan)
                width, decoded_height, values = decode_v3(generated.code)
                self.assertEqual(
                    generated.occupied_cells,
                    plan.total_machine_cells,
                )

                expected = [row + "0" * reset for row in rows][::-1]
                simulation = ExactCmmmSimulation(
                    values,
                    width,
                    decoded_height,
                )
                original_topology = simulation.fixed_topology()
                checkpoints = {
                    plan.first_complete_tick + multiple * plan.logical_period
                    for multiple in range(3)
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
                                plan.output_start_x + plan.logical_period,
                            )
                            for row in range(height)
                        ]
                        self.assertEqual(
                            actual,
                            expected,
                            f"incorrect sparse raster at tick {tick}",
                        )

        self.assertGreater(pruned_cases, 70)


if __name__ == "__main__":
    unittest.main()
