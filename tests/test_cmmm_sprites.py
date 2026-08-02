from __future__ import annotations

import binascii
import hashlib
import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from test_support import SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio.cmmm_sprites import (
    CELL_TYPE_FILENAMES,
    DIRECTION_NAME_BY_VALUE,
    DIRECTION_NAMES,
    EXACT_CMMM_SPRITE_SPECS,
    EXPECTED_CELL_SPRITE_SHA256,
    TEXTURE_PACK_ENV,
    ExactCmmmSpritePackError,
    SpritePackIssueCode,
    SpriteSpec,
    default_texture_pack_path,
    inspect_sprite_pack,
    load_exact_cmmm_sprite_pack,
    resolve_texture_pack_path,
)


def png_chunk(chunk_type: bytes, payload: bytes) -> bytes:
    checksum = binascii.crc32(chunk_type + payload) & 0xFFFFFFFF
    return struct.pack(">I", len(payload)) + chunk_type + payload + struct.pack(">I", checksum)


def make_png(width: int, height: int, rgba: tuple[int, int, int, int]) -> bytes:
    signature = b"\x89PNG\r\n\x1a\n"
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    scanline = b"\x00" + bytes(rgba) * width
    pixels = zlib.compress(scanline * height)
    return signature + png_chunk(b"IHDR", ihdr) + png_chunk(b"IDAT", pixels) + png_chunk(b"IEND", b"")


def write_fake_pack(root: Path, count: int = 3) -> tuple[SpriteSpec, ...]:
    specs: list[SpriteSpec] = []
    for cell_type in range(count):
        filename = f"cell_{cell_type}.png"
        payload = make_png(16, 16, (cell_type * 30, 80, 160, 255))
        (root / filename).write_bytes(payload)
        specs.append(
            SpriteSpec(
                cell_type=cell_type,
                filename=filename,
                sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
    return tuple(specs)


class ExactCmmmSpriteTests(unittest.TestCase):
    def test_public_mapping_and_direction_constants_match_cmmm(self) -> None:
        self.assertEqual(
            dict(CELL_TYPE_FILENAMES),
            {
                0: "generator.png",
                1: "CWspinner_alt.png",
                2: "CCWspinner_alt.png",
                3: "mover.png",
                4: "slide.png",
                5: "push.png",
                6: "immobile.png",
                7: "enemy.png",
                8: "trash.png",
            },
        )
        self.assertEqual(DIRECTION_NAMES, ("Right", "Down", "Left", "Up"))
        self.assertEqual(dict(DIRECTION_NAME_BY_VALUE), dict(enumerate(DIRECTION_NAMES)))
        self.assertEqual(
            tuple(spec.cell_type for spec in EXACT_CMMM_SPRITE_SPECS),
            tuple(range(9)),
        )
        self.assertEqual(
            tuple(spec.sha256 for spec in EXACT_CMMM_SPRITE_SPECS),
            tuple(EXPECTED_CELL_SPRITE_SHA256[index] for index in range(9)),
        )

    def test_path_resolution_prefers_explicit_then_environment_then_default(self) -> None:
        environment = {
            "USERPROFILE": str(Path("profile")),
            TEXTURE_PACK_ENV: str(Path("override") / "Default"),
        }
        self.assertEqual(
            resolve_texture_pack_path(Path("explicit") / "Default", env=environment),
            Path("explicit") / "Default",
        )
        self.assertEqual(
            resolve_texture_pack_path(env=environment),
            Path("override") / "Default",
        )
        environment.pop(TEXTURE_PACK_ENV)
        self.assertEqual(
            resolve_texture_pack_path(env=environment),
            Path("profile")
            / "AppData"
            / "LocalLow"
            / "LondonH"
            / "Cell Machine Mystic Mod"
            / "texturepacks"
            / "Default",
        )

    def test_temp_pack_validates_without_pillow_or_installed_game(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            specs = write_fake_pack(root)
            status = inspect_sprite_pack(root, specs=specs)

            self.assertTrue(status.ok, status.summary)
            self.assertEqual(status.issues, ())
            self.assertEqual([sprite.cell_type for sprite in status.sprites], [0, 1, 2])
            self.assertTrue(all((sprite.width, sprite.height) == (16, 16) for sprite in status.sprites))
            self.assertTrue(all(sprite.path.parent == root for sprite in status.sprites))

    def test_missing_pack_is_structured_and_load_fails_closed(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            missing = Path(directory) / "not-installed"
            status = inspect_sprite_pack(missing)

            self.assertFalse(status.ok)
            self.assertEqual(status.sprites, ())
            self.assertEqual(status.issues[0].code, SpritePackIssueCode.PACK_MISSING)
            self.assertEqual(status.issues[0].path, missing)
            self.assertIn("not found", status.summary)
            with self.assertRaises(ExactCmmmSpritePackError) as caught:
                load_exact_cmmm_sprite_pack(missing)
            self.assertEqual(caught.exception.status, status)

    def test_missing_file_is_reported_by_cell_type_and_filename(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = make_png(16, 16, (1, 2, 3, 255))
            spec = SpriteSpec(4, "slide.png", hashlib.sha256(payload).hexdigest())
            status = inspect_sprite_pack(root, specs=(spec,))

            self.assertFalse(status.ok)
            issue = status.issues[0]
            self.assertEqual(issue.code, SpritePackIssueCode.FILE_MISSING)
            self.assertEqual(issue.cell_type, 4)
            self.assertEqual(issue.filename, "slide.png")

    def test_wrong_dimensions_and_hash_are_both_reported(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = make_png(8, 12, (1, 2, 3, 255))
            (root / "mover.png").write_bytes(payload)
            spec = SpriteSpec(3, "mover.png", "0" * 64)
            status = inspect_sprite_pack(root, specs=(spec,))

            self.assertFalse(status.ok)
            self.assertEqual(
                {issue.code for issue in status.issues},
                {
                    SpritePackIssueCode.DIMENSIONS_MISMATCH,
                    SpritePackIssueCode.HASH_MISMATCH,
                },
            )
            dimensions = next(
                issue
                for issue in status.issues
                if issue.code == SpritePackIssueCode.DIMENSIONS_MISMATCH
            )
            self.assertEqual((dimensions.expected, dimensions.actual), ("16x16", "8x12"))

    def test_non_png_with_matching_hash_is_still_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            payload = b"this is not a png"
            (root / "trash.png").write_bytes(payload)
            spec = SpriteSpec(8, "trash.png", hashlib.sha256(payload).hexdigest())
            status = inspect_sprite_pack(root, specs=(spec,))

            self.assertFalse(status.ok)
            self.assertEqual(status.issues[0].code, SpritePackIssueCode.INVALID_PNG)

    def test_user_owned_default_pack_is_exact_when_installed(self) -> None:
        root = default_texture_pack_path()
        if not root.is_dir():
            self.skipTest("Cell Machine Mystic Mod Default texture pack is not installed")

        pack = load_exact_cmmm_sprite_pack(root)
        self.assertEqual(pack.root, root)
        self.assertEqual(len(pack.sprites), 9)
        for cell_type in range(9):
            sprite = pack.sprite_for(cell_type)
            self.assertEqual(sprite.filename, CELL_TYPE_FILENAMES[cell_type])
            self.assertEqual(sprite.sha256, EXPECTED_CELL_SPRITE_SHA256[cell_type])
            self.assertEqual(pack.path_for(cell_type), root / sprite.filename)


if __name__ == "__main__":
    unittest.main()
