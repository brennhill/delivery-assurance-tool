"""The entry point reports its release and routes commands (bead dat-prd.11)."""

import contextlib
import io
import unittest
from unittest.mock import patch

from delivery_assurance.main import main
from delivery_assurance.platform import release


class VersionTests(unittest.TestCase):
    def run_main(self, argv):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            status = main(argv)
        return status, stdout.getvalue(), stderr.getvalue()

    def test_version_flags_print_the_installed_release(self):
        with patch.object(release, "version", return_value="9.8.7"):
            for flag in ("--version", "-V"):
                with self.subTest(flag):
                    self.assertEqual(self.run_main([flag]), (0, "delivery-assurance 9.8.7\n", ""))

    def test_uninstalled_tree_reports_unknown(self):
        missing = release.PackageNotFoundError("delivery-assurance-tool")
        with patch.object(release, "version", side_effect=missing):
            self.assertEqual(release.tool_version(), "unknown")

    def test_version_is_only_recognized_first(self):
        status, _, stderr = self.run_main(["bogus", "--version"])
        self.assertEqual(status, 2)
        self.assertIn("unknown command 'bogus'", stderr)


if __name__ == "__main__":
    unittest.main()
