#!/usr/bin/env python3
"""
Build dist/openstick-ufi003-linux.zip: a raw eMMC image for UFI003 sticks.

The community UFI003 package (joe12801/openstick-debian) only holds single partition
images and expects a stick that already has the OpenStick partition table. A stick with
factory Android has no 'rootfs' partition, so this script places the same files on the
OpenStick partition table and produces one full_emmc.bin. The installer then injects the
stick's own calibration and grows rootfs to the real eMMC size before flashing.
"""

import hashlib
import struct
import sys
import zipfile
import zlib
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

from openstick.edl import SECTOR_SIZE, expand_rootfs_to_device, parse_gpt_from_raw_image  # noqa: E402
from openstick.releases import calculate_sha256, download_with_progress  # noqa: E402

BASE_URL = "https://github.com/joe12801/openstick-debian/releases/download/v6.12.1-openstick/"
PACKAGE = "openstick-debian-13.8-6.12.1-ufi003.zip"
SOURCES = {
    PACKAGE: "28164dbb0409cb2c81569b89ac9c4d8cf968658c24b0957e6a19f0a09d842c1a",
    "gpt_both0.bin": "ffc7bd063be34a3e06f78d0c80eb86b38c5c00a80a86cbb628e0ca9064d7d28c",
}
# partition -> file in the package. Calibration partitions stay blank: the installer fills them.
PARTITION_FILES = {
    "hyp": "hyp.mbn",
    "rpm": "rpm.mbn",
    "sbl1": "sbl1.mbn",
    "tz": "tz.mbn",
    "aboot": "aboot.mbn",
    "boot": "boot.img",
    "rootfs": "rootfs.img",
}
CHUNK = 4 * 1024 * 1024


def fetch_sources(src_dir: Path) -> None:
    for name, sha256 in SOURCES.items():
        path = src_dir / name
        if not path.is_file() or calculate_sha256(path) != sha256:
            if not download_with_progress(BASE_URL + name, path):
                raise SystemExit(f"[-] Could not download {name}.")
            if calculate_sha256(path) != sha256:
                path.unlink()
                raise SystemExit(f"[-] SHA-256 mismatch for {name}.")
        print(f"[+] {name}: SHA-256 verified")


def build_image(package: Path, gpt_file: Path, image: Path) -> None:
    # gpt_both0.bin starts with a normal protective MBR, GPT header and entry table (34 sectors).
    image.write_bytes(gpt_file.read_bytes()[: 34 * SECTOR_SIZE])
    gpt = parse_gpt_from_raw_image(image)
    with zipfile.ZipFile(package) as z, open(image, "r+b") as out:
        for part, name in PARTITION_FILES.items():
            size = z.getinfo(name).file_size
            slot = gpt[part]
            # rootfs is a placeholder in the template and is resized below.
            if part != "rootfs" and size > slot["byte_size"]:
                raise SystemExit(f"[-] {name} does not fit in partition {part}.")
            out.seek(slot["byte_offset"])
            with z.open(name) as src:
                while chunk := src.read(CHUNK):
                    out.write(chunk)
            if part == "rootfs":
                end = slot["start_sector"] + -(-size // SECTOR_SIZE)
    ok, reason = expand_rootfs_to_device(image, end + 33)
    if not ok:
        raise SystemExit(f"[-] {reason}")


def check_image(package: Path, image: Path) -> None:
    """Read the finished image back: both GPT copies and every partition's content."""
    gpt = parse_gpt_from_raw_image(image)
    total = gpt["__metadata__"]["total_sectors"]
    if image.stat().st_size != total * SECTOR_SIZE:
        raise SystemExit("[-] Image size does not match its GPT.")
    with zipfile.ZipFile(package) as z, open(image, "rb") as f:
        for lba in (1, total - 1):
            f.seek(lba * SECTOR_SIZE)
            header = bytearray(f.read(92))
            crc, table_crc = struct.unpack_from("<I", header, 16)[0], struct.unpack_from("<I", header, 88)[0]
            struct.pack_into("<I", header, 16, 0)
            f.seek(struct.unpack_from("<Q", header, 72)[0] * SECTOR_SIZE)
            if zlib.crc32(bytes(header)) != crc or zlib.crc32(f.read(32 * SECTOR_SIZE)) != table_crc:
                raise SystemExit(f"[-] GPT checksum error at sector {lba}.")
        for part, name in PARTITION_FILES.items():
            want, got = hashlib.sha256(), hashlib.sha256()
            f.seek(gpt[part]["byte_offset"])
            with z.open(name) as src:
                while chunk := src.read(CHUNK):
                    want.update(chunk)
                    got.update(f.read(len(chunk)))
            if want.digest() != got.digest():
                raise SystemExit(f"[-] Partition {part} does not match {name}.")
    print(f"[+] Image checked: {len(PARTITION_FILES)} partitions and both GPT copies are correct")


def main() -> None:
    work = PROJECT_ROOT / ".cache" / "ufi003"
    src_dir = work / "src"
    src_dir.mkdir(parents=True, exist_ok=True)
    fetch_sources(src_dir)
    image = work / "full_emmc.bin"
    print("[*] Building full_emmc.bin...")
    build_image(src_dir / PACKAGE, src_dir / "gpt_both0.bin", image)
    check_image(src_dir / PACKAGE, image)

    target = PROJECT_ROOT / "dist" / "openstick-ufi003-linux.zip"
    target.parent.mkdir(exist_ok=True)
    print(f"[*] Compressing to dist/{target.name}...")
    partial = target.with_suffix(".part")
    with zipfile.ZipFile(partial, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        z.write(image, "full_emmc.bin")
    partial.replace(target)
    image.unlink()
    print(f"[+] Ready: dist/{target.name} ({target.stat().st_size / 1e6:.0f} MB)")


if __name__ == "__main__":
    main()
