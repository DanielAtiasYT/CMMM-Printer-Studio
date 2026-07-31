from __future__ import annotations

import string
import unittest

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.text_tools import (
    DEFAULT_FONT_ID,
    DEFAULT_LETTER_SPACING,
    DEFAULT_LINE_SPACING,
    DEFAULT_WORD_SPACING,
    FONT_IDS,
    FONT_NAMES,
    TextRenderError,
    UnknownFontError,
    UnsupportedCharacterError,
    font_id_from_name,
    get_font,
    list_fonts,
    render_text,
    validate_text,
)


CREATURE_PERIOD_GOLDEN = (
    ".###......................#.......................#...............",
    "#...#.#.##...###...###....#...#...#.#.##...###....#...............",
    "#.....##..#.#...#.....#.#####.#...#.##..#.#...#...#...............",
    "#.....#.....#####..####...#...#...#.#.....#####...#...............",
    "#...#.#.....#.....#...#...#...#..##.#.....#.......................",
    ".###..#......####..####....##..##.#.#......####...#...............",
)

ASCII_ALPHANUMERIC = string.ascii_uppercase + string.ascii_lowercase + string.digits


def raster_rows(
    pixels: tuple[tuple[int, int], ...],
    width: int,
    height: int,
) -> tuple[str, ...]:
    pixel_set = set(pixels)
    return tuple(
        "".join("#" if (x, y) in pixel_set else "." for x in range(width))
        for y in range(height)
    )


class TextToolsTests(unittest.TestCase):
    def test_historical_default_and_three_modern_fonts_are_stable(self) -> None:
        fonts = list_fonts()
        self.assertEqual(
            FONT_IDS,
            (
                "original_6row",
                "classic_5x7",
                "compact_3x5",
                "bold_5x7",
            ),
        )
        self.assertEqual(tuple(font.id for font in fonts), FONT_IDS)
        self.assertEqual(tuple(font.name for font in fonts), FONT_NAMES)
        self.assertEqual(DEFAULT_FONT_ID, "original_6row")
        self.assertIs(get_font(DEFAULT_FONT_ID), fonts[0])
        self.assertEqual(font_id_from_name(fonts[1].name), fonts[1].id)

    def test_defaults_match_the_verified_historical_cell_layout(self) -> None:
        self.assertEqual(DEFAULT_LETTER_SPACING, 1)
        self.assertEqual(DEFAULT_WORD_SPACING, 5)
        self.assertEqual(DEFAULT_LINE_SPACING, 1)

    def test_original_font_preserves_recovered_glyphs_and_named_additions(
        self,
    ) -> None:
        original = get_font("original_6row")
        recovered = ' !",.ABCDGIKMOTWacdeghiklmnoprstuvwy'
        self.assertTrue(set(recovered).issubset(original.glyphs))
        expected_additions = set(ASCII_ALPHANUMERIC) - set(recovered)
        self.assertEqual(set(original.glyphs) - set(recovered), expected_additions)
        self.assertEqual(original.height, 6)
        self.assertFalse(original.fold_case)
        self.assertIsNone(original.fallback_character)
        self.assertFalse(validate_text(ASCII_ALPHANUMERIC))
        self.assertTrue(validate_text("?"))

    def test_original_font_supports_requested_upper_h_and_lower_f(self) -> None:
        upper_h = render_text("H")
        lower_f = render_text("f")
        self.assertEqual(
            raster_rows(upper_h.pixels, 5, 6),
            (
                "#...#",
                "#...#",
                "#####",
                "#...#",
                "#...#",
                "#...#",
            ),
        )
        self.assertEqual(
            raster_rows(lower_f.pixels, 5, 6),
            (
                ".###.",
                ".#...",
                "####.",
                ".#...",
                ".#...",
                ".#...",
            ),
        )

    def test_every_font_strictly_renders_all_letters_and_digits(self) -> None:
        for font_id in FONT_IDS:
            with self.subTest(font_id=font_id):
                self.assertEqual(
                    validate_text(ASCII_ALPHANUMERIC, font_id=font_id),
                    (),
                )
                rendered = render_text(
                    ASCII_ALPHANUMERIC,
                    font_id=font_id,
                )
                self.assertFalse(rendered.empty)
                self.assertEqual(
                    rendered.metrics.character_count,
                    len(ASCII_ALPHANUMERIC),
                )
                self.assertEqual(
                    rendered.metrics.glyph_count,
                    len(ASCII_ALPHANUMERIC),
                )
                self.assertEqual(rendered.metrics.replacement_count, 0)

    def test_original_has_explicit_distinct_5_by_6_alphanumeric_glyphs(
        self,
    ) -> None:
        original = get_font("original_6row")
        self.assertTrue(set(ASCII_ALPHANUMERIC).issubset(original.glyphs))

        normalized_shapes: dict[tuple[tuple[int, int], ...], str] = {}
        for character in ASCII_ALPHANUMERIC:
            with self.subTest(character=character):
                glyph = original.glyphs[character]
                self.assertEqual(original.resolved_character(character), character)
                self.assertEqual(len(glyph), 6)
                self.assertTrue(all(len(row) == 5 for row in glyph))
                self.assertTrue(all(set(row) <= {".", "#"} for row in glyph))
                self.assertTrue(any("#" in row for row in glyph))

                shape = render_text(character).pixels
                self.assertNotIn(
                    shape,
                    normalized_shapes,
                    msg=(
                        f"{character!r} duplicates the visible shape of "
                        f"{normalized_shapes.get(shape)!r}"
                    ),
                )
                normalized_shapes[shape] = character

        for uppercase, lowercase in zip(
            string.ascii_uppercase,
            string.ascii_lowercase,
            strict=True,
        ):
            self.assertNotEqual(
                original.glyphs[uppercase],
                original.glyphs[lowercase],
            )
        self.assertEqual(
            len({original.glyphs[digit] for digit in string.digits}),
            len(string.digits),
        )

    def test_creature_period_matches_exact_saved_66_by_6_raster(self) -> None:
        rendered = render_text("Creature!  ")
        self.assertEqual(rendered.metrics.font_id, "original_6row")
        self.assertEqual(rendered.metrics.character_count, 11)
        self.assertEqual(rendered.metrics.line_widths, (65,))
        self.assertEqual(rendered.metrics.layout_width, 65)
        self.assertEqual(rendered.metrics.layout_height, 6)
        self.assertEqual(rendered.height, 6)

        # The verified printer is cyclic: its final one-column separator is the
        # boundary before the next C, making one exact period 66 columns.
        actual_period = raster_rows(rendered.pixels, 66, 6)
        self.assertEqual(actual_period, CREATURE_PERIOD_GOLDEN)

        repeated = render_text("Creature!  C")
        second_c_pixels = {
            (x, y) for x, y in repeated.pixels if x >= 66
        }
        self.assertTrue(second_c_pixels)
        self.assertEqual(min(x for x, _y in second_c_pixels), 66)
        self.assertEqual(
            raster_rows(
                tuple((x, y) for x, y in repeated.pixels if x < 66),
                66,
                6,
            ),
            CREATURE_PERIOD_GOLDEN,
        )

    def test_two_prior_printer_phrases_have_exact_historical_widths(self) -> None:
        carcosa = '"I wear no mask," the King whispered, revealing Carcosa.'
        attribution = (
            "C.M.M.M Is The Game, The Original Machine Was Made By "
            "DanielAtias."
        )
        self.assertEqual(len(carcosa), 56)
        self.assertEqual(len(attribution), 66)
        self.assertEqual(render_text(carcosa).metrics.layout_width, 335)
        self.assertEqual(render_text(attribution).metrics.layout_width, 395)

    def test_original_font_preserves_recovered_mixed_case(self) -> None:
        uppercase = render_text("C")
        lowercase = render_text("c")
        self.assertNotEqual(uppercase.pixels, lowercase.pixels)
        self.assertFalse(validate_text("Creature!"))

    def test_classic_a_has_exact_known_5x7_shape(self) -> None:
        rendered = render_text("A", font_id="classic_5x7")
        self.assertEqual(
            raster_rows(rendered.pixels, rendered.width, rendered.height),
            (
                ".###.",
                "#...#",
                "#...#",
                "#####",
                "#...#",
                "#...#",
                "#...#",
            ),
        )
        self.assertEqual(rendered.pixel_count, 18)
        self.assertEqual((rendered.width, rendered.height), (5, 7))

    def test_modern_fonts_map_lowercase_to_uppercase(self) -> None:
        for font_id in ("classic_5x7", "compact_3x5", "bold_5x7"):
            self.assertEqual(
                render_text("carcosa", font_id=font_id).pixels,
                render_text("CARCOSA", font_id=font_id).pixels,
            )

    def test_all_fonts_render_shared_text_with_distinct_results(self) -> None:
        results = [
            render_text("Creature!", font_id=font_id)
            for font_id in FONT_IDS
        ]
        self.assertTrue(all(not result.empty for result in results))
        self.assertEqual(len({result.pixels for result in results}), 4)
        self.assertEqual(
            [result.metrics.font_id for result in results],
            list(FONT_IDS),
        )

    def test_letter_and_word_spacing_are_exact_character_cells(self) -> None:
        adjacent = render_text("AA", letter_spacing=3)
        word = render_text("A A", letter_spacing=2, word_spacing=9)
        self.assertEqual(adjacent.width, 5 + 3 + 5)
        self.assertEqual(word.width, 5 + 2 + 9 + 2 + 5)
        self.assertEqual(adjacent.metrics.line_widths, (13,))
        self.assertEqual(word.metrics.line_widths, (23,))

    def test_multiline_and_blank_lines_preserve_line_spacing(self) -> None:
        rendered = render_text("A\n\nA", line_spacing=3)
        self.assertEqual(rendered.metrics.line_count, 3)
        self.assertEqual(rendered.metrics.line_widths, (5, 0, 5))
        self.assertEqual(rendered.metrics.layout_height, 3 * 6 + 2 * 3)
        self.assertEqual(rendered.height, 6 + 2 * (6 + 3))
        self.assertEqual(min(y for _x, y in rendered.pixels), 0)
        self.assertEqual(
            max(y for _x, y in rendered.pixels),
            rendered.height - 1,
        )

    def test_output_is_sparse_stable_and_normalized_at_origin(self) -> None:
        first = render_text(" !")
        second = render_text(" !")
        self.assertEqual(first, second)
        self.assertEqual(
            first.pixels,
            tuple(sorted(first.pixels, key=lambda pixel: (pixel[1], pixel[0]))),
        )
        self.assertEqual(min(x for x, _y in first.pixels), 0)
        self.assertEqual(min(y for _x, y in first.pixels), 0)
        self.assertEqual(max(x for x, _y in first.pixels), first.width - 1)
        self.assertEqual(max(y for _x, y in first.pixels), first.height - 1)

    def test_empty_and_whitespace_only_text_have_no_pixels(self) -> None:
        empty = render_text("")
        spaces = render_text("  \n ")
        self.assertTrue(empty.empty)
        self.assertEqual((empty.width, empty.height), (0, 0))
        self.assertEqual(empty.metrics.line_count, 1)
        self.assertTrue(spaces.empty)
        self.assertEqual(spaces.metrics.line_count, 2)
        self.assertEqual(spaces.metrics.line_widths, (11, 5))

    def test_tabs_act_as_configurable_consecutive_space_cells(self) -> None:
        rendered = render_text("A\tA", word_spacing=2, tab_size=3)
        self.assertEqual(rendered.width, 5 + 4 + 3 * 2 + 5)
        self.assertEqual(rendered.metrics.line_widths, (20,))

    def test_crlf_and_cr_are_normalized_as_newlines(self) -> None:
        self.assertEqual(
            render_text("A\r\nB\rC"),
            render_text("A\nB\nC"),
        )

    def test_common_unicode_maps_sensibly_in_complete_modern_font(self) -> None:
        self.assertEqual(
            render_text("caf\u00e9", font_id="classic_5x7").pixels,
            render_text("CAFE", font_id="classic_5x7").pixels,
        )
        self.assertEqual(
            render_text(
                "\u201cHi\u201d\u2014",
                font_id="classic_5x7",
            ).pixels,
            render_text('"HI"-', font_id="classic_5x7").pixels,
        )

    def test_strict_validation_reports_every_location(self) -> None:
        source = "OK\U0001f642\nNO\u2603"
        issues = validate_text(source, font_id="classic_5x7")
        self.assertEqual(
            [
                (issue.line, issue.column, issue.character)
                for issue in issues
            ],
            [(1, 3, "\U0001f642"), (2, 3, "\u2603")],
        )
        with self.assertRaises(UnsupportedCharacterError) as caught:
            render_text(source, font_id="classic_5x7")
        self.assertEqual(caught.exception.issues, issues)
        self.assertIn("1:3", str(caught.exception))

    def test_replace_policy_uses_question_mark_in_modern_fonts(self) -> None:
        rendered = render_text(
            "A\U0001f642",
            font_id="classic_5x7",
            unsupported="replace",
        )
        expected = render_text("A?", font_id="classic_5x7")
        self.assertEqual(rendered.pixels, expected.pixels)
        self.assertEqual(rendered.metrics.replacement_count, 1)
        self.assertEqual(rendered.metrics.glyph_count, 2)

    def test_original_font_never_invents_an_unknown_replacement(self) -> None:
        with self.assertRaises(UnsupportedCharacterError) as caught:
            render_text("Creature?", unsupported="replace")
        self.assertEqual(caught.exception.issues[0].column, 9)

    def test_invalid_font_spacing_and_policy_have_useful_errors(self) -> None:
        with self.assertRaisesRegex(UnknownFontError, "Available fonts"):
            render_text("A", font_id="missing")
        with self.assertRaisesRegex(TextRenderError, "Letter spacing"):
            render_text("A", letter_spacing=-1)
        with self.assertRaisesRegex(TextRenderError, "whole number"):
            render_text("A", word_spacing=True)
        with self.assertRaisesRegex(TextRenderError, "policy"):
            render_text("A", unsupported="silently_delete")


if __name__ == "__main__":
    unittest.main()
