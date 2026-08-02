"""Locate and validate Cell Machine Mystic Mod's original cell sprites.

The application deliberately does not redistribute CMMM's textures.  Instead,
this module discovers the ``Default`` texture pack installed by the user's own
copy of the game and accepts it only when all nine sprite files are byte-for-byte
the audited originals.
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import MappingProxyType
from typing import Final, Iterable, Mapping


TEXTURE_PACK_ENV: Final = "CMMM_DEFAULT_TEXTURE_PACK"
DEFAULT_TEXTURE_PACK_PARTS: Final = (
    "AppData",
    "LocalLow",
    "LondonH",
    "Cell Machine Mystic Mod",
    "texturepacks",
    "Default",
)
EXPECTED_SPRITE_SIZE: Final = (16, 16)

# These direction values are the same values stored in CMMM V3 level codes.
DIRECTION_NAMES: Final = ("Right", "Down", "Left", "Up")
DIRECTION_NAME_BY_VALUE: Final[Mapping[int, str]] = MappingProxyType(
    dict(enumerate(DIRECTION_NAMES))
)

# Cell type order from CMMM's own Default texture pack / level format.
CELL_TYPE_FILENAMES: Final[Mapping[int, str]] = MappingProxyType(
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
    }
)

EXPECTED_CELL_SPRITE_SHA256: Final[Mapping[int, str]] = MappingProxyType(
    {
        0: "A6A03A37B18AD9ADF1DB3046A7FBF6B9EDE9605115E4C13C62ACD0174874D182",
        1: "9B3E4FFA567960DF950A4AD1F37CCD8BB143F164BB51E7DB79DD099C0A6C1494",
        2: "4F04ED98EFA785B560886B5299387197B40EA4588CCA66815AA1963AA247C87E",
        3: "59FABF22B552A783189CF11A1C29031DBE04B935286166300C375853B3CE55D2",
        4: "48E2104DE51B689DF464E3DFD4D1FD20DCFEA165DE65C956992D3B1B2C83A058",
        5: "6BB3211A8D6046528AC5ABEEB45D5217AEB9C1EB04F387BB2E9D64172215A3CC",
        6: "D3437EE06D6C6CF4107A9C411C498C0CBD59A2F41B648661F67BAB8F89946C6F",
        7: "E429FBAD94519F9CD43947D600749B6F610B153F7E7714F23542FE180D136547",
        8: "41B31732EC4E9405818FE996C841DFCD31749A81B3771479941D577CEC27604A",
    }
)


@dataclass(frozen=True)
class SpriteSpec:
    """Expected identity of one exact CMMM cell sprite."""

    cell_type: int
    filename: str
    sha256: str
    size: tuple[int, int] = EXPECTED_SPRITE_SIZE

    def __post_init__(self) -> None:
        digest = self.sha256.upper()
        if len(digest) != 64 or any(character not in "0123456789ABCDEF" for character in digest):
            raise ValueError(f"invalid SHA256 for {self.filename!r}")
        if self.cell_type < 0:
            raise ValueError("cell_type must be non-negative")
        if not self.filename or Path(self.filename).name != self.filename:
            raise ValueError("filename must be a single non-empty path component")
        if self.size[0] <= 0 or self.size[1] <= 0:
            raise ValueError("sprite dimensions must be positive")
        object.__setattr__(self, "sha256", digest)


EXACT_CMMM_SPRITE_SPECS: Final = tuple(
    SpriteSpec(
        cell_type=cell_type,
        filename=CELL_TYPE_FILENAMES[cell_type],
        sha256=EXPECTED_CELL_SPRITE_SHA256[cell_type],
    )
    for cell_type in range(9)
)


class SpritePackIssueCode(str, Enum):
    PACK_MISSING = "pack_missing"
    PACK_NOT_DIRECTORY = "pack_not_directory"
    FILE_MISSING = "file_missing"
    FILE_UNREADABLE = "file_unreadable"
    INVALID_PNG = "invalid_png"
    DIMENSIONS_MISMATCH = "dimensions_mismatch"
    HASH_MISMATCH = "hash_mismatch"


@dataclass(frozen=True)
class SpritePackIssue:
    """Machine-readable validation failure with a user-readable explanation."""

    code: SpritePackIssueCode
    path: Path
    message: str
    cell_type: int | None = None
    filename: str | None = None
    expected: str | None = None
    actual: str | None = None


@dataclass(frozen=True)
class ExactCmmmSprite:
    cell_type: int
    filename: str
    path: Path
    sha256: str
    width: int
    height: int


@dataclass(frozen=True)
class SpritePackStatus:
    """Non-throwing result returned by :func:`inspect_sprite_pack`."""

    root: Path
    sprites: tuple[ExactCmmmSprite, ...]
    issues: tuple[SpritePackIssue, ...]

    @property
    def ok(self) -> bool:
        return not self.issues

    @property
    def summary(self) -> str:
        if self.ok:
            return f"Exact CMMM sprites ready ({len(self.sprites)} files) at {self.root}"
        details = "; ".join(issue.message for issue in self.issues)
        return f"Exact CMMM sprites unavailable at {self.root}: {details}"


@dataclass(frozen=True)
class ExactCmmmSpritePack:
    """A fully validated, fail-closed set of the nine original sprites."""

    root: Path
    sprites: tuple[ExactCmmmSprite, ...]

    def sprite_for(self, cell_type: int) -> ExactCmmmSprite:
        if isinstance(cell_type, int) and cell_type >= 0:
            for sprite in self.sprites:
                if sprite.cell_type == cell_type:
                    return sprite
        raise KeyError(f"unknown CMMM cell type: {cell_type!r}")

    def path_for(self, cell_type: int) -> Path:
        return self.sprite_for(cell_type).path


class ExactCmmmSpritePackError(RuntimeError):
    """Raised when a requested sprite pack is absent or not byte-exact."""

    def __init__(self, status: SpritePackStatus) -> None:
        self.status = status
        super().__init__(status.summary)


def default_texture_pack_path(
    *,
    user_profile: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Return CMMM's normal per-user ``Default`` texture-pack location."""

    environment = os.environ if env is None else env
    if user_profile is None:
        profile_text = environment.get("USERPROFILE")
        profile = Path(profile_text) if profile_text else Path.home()
    else:
        profile = Path(user_profile)
    return profile.joinpath(*DEFAULT_TEXTURE_PACK_PARTS)


def resolve_texture_pack_path(
    texture_pack: str | os.PathLike[str] | None = None,
    *,
    user_profile: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> Path:
    """Resolve explicit path, environment override, then CMMM's default path."""

    if texture_pack is not None:
        return Path(texture_pack).expanduser()
    environment = os.environ if env is None else env
    override = environment.get(TEXTURE_PACK_ENV)
    if override:
        return Path(override).expanduser()
    return default_texture_pack_path(user_profile=user_profile, env=environment)


def _png_dimensions(header: bytes) -> tuple[int, int]:
    if len(header) < 24 or header[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("file does not have a PNG signature and IHDR header")
    if header[8:12] != b"\x00\x00\x00\r" or header[12:16] != b"IHDR":
        raise ValueError("PNG does not begin with a valid IHDR chunk")
    width = int.from_bytes(header[16:20], "big")
    height = int.from_bytes(header[20:24], "big")
    if width <= 0 or height <= 0:
        raise ValueError("PNG dimensions are not positive")
    return width, height


def _read_identity(path: Path) -> tuple[str, tuple[int, int]]:
    digest = hashlib.sha256()
    header = bytearray()
    with path.open("rb") as stream:
        while chunk := stream.read(128 * 1024):
            digest.update(chunk)
            if len(header) < 24:
                header.extend(chunk[: 24 - len(header)])
    return digest.hexdigest().upper(), _png_dimensions(bytes(header))


def inspect_sprite_pack(
    texture_pack: str | os.PathLike[str] | None = None,
    *,
    specs: Iterable[SpriteSpec] = EXACT_CMMM_SPRITE_SPECS,
    user_profile: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> SpritePackStatus:
    """Validate a pack without throwing, returning structured failure details."""

    root = resolve_texture_pack_path(
        texture_pack,
        user_profile=user_profile,
        env=env,
    )
    if not root.exists():
        issue = SpritePackIssue(
            code=SpritePackIssueCode.PACK_MISSING,
            path=root,
            message="the CMMM Default texture-pack directory was not found",
            expected="directory",
            actual="missing",
        )
        return SpritePackStatus(root, (), (issue,))
    if not root.is_dir():
        issue = SpritePackIssue(
            code=SpritePackIssueCode.PACK_NOT_DIRECTORY,
            path=root,
            message="the configured CMMM texture-pack path is not a directory",
            expected="directory",
            actual="file",
        )
        return SpritePackStatus(root, (), (issue,))

    sprites: list[ExactCmmmSprite] = []
    issues: list[SpritePackIssue] = []
    normalized_specs = tuple(sorted(specs, key=lambda spec: spec.cell_type))
    for spec in normalized_specs:
        path = root / spec.filename
        if not path.is_file():
            issues.append(
                SpritePackIssue(
                    code=SpritePackIssueCode.FILE_MISSING,
                    path=path,
                    message=f"required original sprite {spec.filename!r} is missing",
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                    expected="file",
                    actual="missing",
                )
            )
            continue
        try:
            actual_hash, dimensions = _read_identity(path)
        except (OSError, PermissionError) as error:
            issues.append(
                SpritePackIssue(
                    code=SpritePackIssueCode.FILE_UNREADABLE,
                    path=path,
                    message=f"could not read {spec.filename!r}: {error}",
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                )
            )
            continue
        except ValueError as error:
            issues.append(
                SpritePackIssue(
                    code=SpritePackIssueCode.INVALID_PNG,
                    path=path,
                    message=f"{spec.filename!r} is not a valid PNG: {error}",
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                    expected="PNG",
                    actual="invalid",
                )
            )
            continue

        sprite_is_valid = True
        if dimensions != spec.size:
            issues.append(
                SpritePackIssue(
                    code=SpritePackIssueCode.DIMENSIONS_MISMATCH,
                    path=path,
                    message=(
                        f"{spec.filename!r} is {dimensions[0]}x{dimensions[1]}, "
                        f"expected {spec.size[0]}x{spec.size[1]}"
                    ),
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                    expected=f"{spec.size[0]}x{spec.size[1]}",
                    actual=f"{dimensions[0]}x{dimensions[1]}",
                )
            )
            sprite_is_valid = False
        if actual_hash != spec.sha256:
            issues.append(
                SpritePackIssue(
                    code=SpritePackIssueCode.HASH_MISMATCH,
                    path=path,
                    message=f"{spec.filename!r} is not the audited original CMMM sprite",
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                    expected=spec.sha256,
                    actual=actual_hash,
                )
            )
            sprite_is_valid = False
        if sprite_is_valid:
            sprites.append(
                ExactCmmmSprite(
                    cell_type=spec.cell_type,
                    filename=spec.filename,
                    path=path,
                    sha256=actual_hash,
                    width=dimensions[0],
                    height=dimensions[1],
                )
            )

    return SpritePackStatus(root, tuple(sprites), tuple(issues))


def load_exact_cmmm_sprite_pack(
    texture_pack: str | os.PathLike[str] | None = None,
    *,
    user_profile: str | os.PathLike[str] | None = None,
    env: Mapping[str, str] | None = None,
) -> ExactCmmmSpritePack:
    """Load the nine audited originals, or fail closed with structured status."""

    status = inspect_sprite_pack(
        texture_pack,
        user_profile=user_profile,
        env=env,
    )
    if not status.ok:
        raise ExactCmmmSpritePackError(status)
    return ExactCmmmSpritePack(status.root, status.sprites)
