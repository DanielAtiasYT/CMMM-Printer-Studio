from __future__ import annotations

import tomllib
import unittest

from test_support import PROJECT_ROOT, SOURCE_ROOT  # noqa: F401

from cmmm_printer_studio import (
    RELEASE_CHANNEL,
    VERSION_NUMBER,
    __version__,
)


class VersionTests(unittest.TestCase):
    def test_runtime_version_is_the_current_beta(self) -> None:
        self.assertEqual(VERSION_NUMBER, "1.4.11")
        self.assertEqual(RELEASE_CHANNEL, "Beta")
        self.assertEqual(__version__, "1.4.11 Beta")

    def test_python_package_version_matches_the_beta(self) -> None:
        with (PROJECT_ROOT / "pyproject.toml").open("rb") as project_file:
            project = tomllib.load(project_file)
        self.assertEqual(project["project"]["version"], "1.4.11b0")

    def test_windows_version_metadata_matches_the_beta(self) -> None:
        version_info = (
            PROJECT_ROOT / "packaging" / "windows_version_info.txt"
        ).read_text(encoding="utf-8")
        compact = "".join(version_info.split())
        self.assertIn("filevers=(1,4,11,0)", compact)
        self.assertIn("prodvers=(1,4,11,0)", compact)
        self.assertIn('StringStruct("FileVersion","1.4.11Beta")', compact)
        self.assertIn(
            'StringStruct("ProductVersion","1.4.11Beta")',
            compact,
        )


if __name__ == "__main__":
    unittest.main()
