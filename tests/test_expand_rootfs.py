"""Tests for fitting a raw image to a stick's eMMC size."""

import struct
import tempfile
import unittest
import zlib
from pathlib import Path

from openstick.edl import check_image_fits, expand_rootfs_to_device, parse_gpt_from_raw_image

ROOTFS_START = 100
FS_SECTORS = 200


def make_image(path: Path, magic: bytes = b"\x53\xef", last_name: str = "rootfs") -> None:
    entries = bytearray(32 * 512)
    for i, (name, start, end) in enumerate([("modemst1", 40, 49), (last_name, ROOTFS_START, 110)]):
        entries[i * 128 : i * 128 + 32] = bytes([i + 1]) * 32
        struct.pack_into("<QQQ", entries, i * 128 + 32, start, end, 0)
        entries[i * 128 + 56 : i * 128 + 56 + len(name) * 2] = name.encode("utf-16le")
    header = bytearray(512)
    struct.pack_into("<8sIIIIQQQQ16sQIII", header, 0, b"EFI PART", 0x10000, 92, 0, 0, 1, 143, 34, 110,
                     b"g" * 16, 2, 128, 128, zlib.crc32(entries))
    data = bytearray((ROOTFS_START + FS_SECTORS) * 512)
    data[512:1024] = header
    data[1024 : 1024 + len(entries)] = entries
    data[40 * 512 : 50 * 512] = b"C" * 5120
    sb = ROOTFS_START * 512 + 1024
    struct.pack_into("<I", data, sb + 4, FS_SECTORS // 2)  # 1 KiB blocks
    data[sb + 56 : sb + 58] = magic
    path.write_bytes(data)


class TestExpandRootfs(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.image = Path(self.tmp.name) / "full_emmc.bin"

    def assert_valid(self, sectors: int):
        data = self.image.read_bytes()
        self.assertEqual(len(data), sectors * 512)
        for lba, other in ((1, sectors - 1), (sectors - 1, 1)):
            h = bytearray(data[lba * 512 : lba * 512 + 92])
            self.assertEqual(struct.unpack_from("<QQ", h, 24), (lba, other))
            crc = struct.unpack_from("<I", h, 16)[0]
            struct.pack_into("<I", h, 16, 0)
            self.assertEqual(zlib.crc32(bytes(h)), crc)
            table = struct.unpack_from("<Q", h, 72)[0] * 512
            self.assertEqual(zlib.crc32(data[table : table + 32 * 512]), struct.unpack_from("<I", h, 88)[0])
        gpt = parse_gpt_from_raw_image(self.image)
        self.assertEqual(gpt["rootfs"]["end_sector"], sectors - 34)
        self.assertEqual(data[40 * 512 : 50 * 512], b"C" * 5120)
        self.assertTrue(check_image_fits(self.image, sectors)[0])
        # Nothing but zeros between the filesystem and the backup GPT.
        self.assertFalse(any(data[(ROOTFS_START + FS_SECTORS) * 512 : (sectors - 33) * 512]))

    def test_grow_then_refit_to_other_sticks(self):
        make_image(self.image)
        for sectors in (1000, 1500, 800):
            ok, reason = expand_rootfs_to_device(self.image, sectors)
            self.assertTrue(ok, reason)
            self.assert_valid(sectors)

    def test_refuses_without_touching_the_image(self):
        for kwargs, sectors in (({}, 320), ({"magic": b"xx"}, 1000), ({"last_name": "userdata"}, 1000)):
            make_image(self.image, **kwargs)
            before = self.image.read_bytes()
            ok, _ = expand_rootfs_to_device(self.image, sectors)
            self.assertFalse(ok)
            self.assertEqual(self.image.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
