import contextlib
import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from openstick import releases


class TestExtraction(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.zip = self.root / "openstick-ufi003-linux.zip"
        with zipfile.ZipFile(self.zip, "w") as z:
            z.writestr("full_emmc.bin", b"x" * 3_000_000)

    def _extract(self):
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            return releases.extract_local_release_zip(self.zip, self.root)

    def test_interrupted_extraction_is_not_reused(self):
        original = zipfile.ZipExtFile.read
        calls = []

        def interrupted(stream, *args):
            calls.append(1)
            if len(calls) == 2:
                raise KeyboardInterrupt
            return original(stream, *args)

        with patch.object(zipfile.ZipExtFile, "read", interrupted), self.assertRaises(KeyboardInterrupt):
            self._extract()
        ok, folder = self._extract()
        self.assertTrue(ok)
        self.assertEqual((folder / "full_emmc.bin").stat().st_size, 3_000_000)
        self.assertFalse(list(folder.parent.glob("*.part")))

    def test_original_image_is_never_used_when_copying_fails(self):
        image = self.root / "mine.bin"
        image.write_bytes(b"x")
        with patch.object(releases.shutil, "copyfile", side_effect=OSError("disk full")), \
             contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(releases.prepare_custom_raw_image(image, self.root), (False, None))


if __name__ == "__main__":
    unittest.main()
