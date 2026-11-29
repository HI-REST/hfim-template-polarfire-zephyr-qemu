#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 HI-REST and the HFIM contributors
# SPDX-License-Identifier: MIT
"""Build a raw disk image with a GPT partition table containing one
partition typed as the "BIOS boot partition" GUID the HSS's
GPT_FindBootSectorIndex() looks for (21686148-6449-6E6F-744E656564454649,
the same well-known GUID GRUB uses - confirmed by reading gpt.c directly,
not a PolarFire-specific value). The partition holds the HSS boot image
(the same format hss-payload-generator already produces for the embedded
path) starting at its first sector.
"""
import struct
import sys
import zlib
import uuid

SECTOR = 512
# QEMU's sd-card model (hw/sd/sd.c) only sets OCR bit 30 (CARD_CAPACITY,
# i.e. SDHC/SDXC block-addressed mode) when size > SDSC_MAX_CAPACITY (2GiB).
# Below that it emulates a real byte-addressed SDSC card, where a CMD17
# argument is a byte offset, not a block number. Microchip's mss_mmc.c
# driver always sends block numbers (srcOffset/512) as the CMD17 argument
# - only correct for SDHC/SDXC - so a small (e.g. 32MB) image gets every
# read silently misaddressed (arg=1 read as byte 1, not byte 512) even
# though the image contents themselves are correct. Must build an image
# > 2GiB so QEMU negotiates SDHC and the two sides agree on addressing.
# QEMU's sd-card model additionally requires the backing image size to be
# an exact power of 2 ("SD card size has to be a power of 2") - 4GiB is
# the next one above the 2GiB SDHC threshold.
IMAGE_SECTORS = 8388608  # 4GiB / 512
GPT_ENTRIES = 128
ENTRY_SIZE = 128

BOOT_TYPE_GUID = uuid.UUID("21686148-6449-6E6F-744E-656564454649")


def guid_to_mixed_endian_bytes(u: uuid.UUID) -> bytes:
    # GPT stores the first three fields little-endian, the last two big-endian.
    b = u.bytes
    return struct.pack("<IHH", *struct.unpack(">IHH", b[0:8])) + b[8:16]


def zlib_hex(data: bytes) -> str:
    """A stable name for the boot image: its length and its CRC-32."""
    return f"{len(data)}-{zlib.crc32(data) & 0xFFFFFFFF:08x}"


def build_image(boot_image_path: str, out_path: str):
    with open(boot_image_path, "rb") as f:
        boot_image = f.read()

    partition_start_lba = 2048  # 1MB alignment, standard practice
    partition_sectors = (len(boot_image) + SECTOR - 1) // SECTOR + 64
    partition_end_lba = partition_start_lba + partition_sectors - 1

    entries_lba = 2
    entries_sectors = (GPT_ENTRIES * ENTRY_SIZE + SECTOR - 1) // SECTOR
    backup_entries_lba = IMAGE_SECTORS - 1 - entries_sectors
    backup_header_lba = IMAGE_SECTORS - 1

    # Named from the boot image, not drawn at random: hfim keys a Golden
    # by the image's content, so a random GUID gave every build of the
    # same program its own Golden. The HSS looks the partition up by its
    # type GUID, never by these two.
    disk_guid = uuid.uuid5(uuid.NAMESPACE_OID, "hfim-gpt-disk/" + zlib_hex(boot_image))
    part_guid = uuid.uuid5(uuid.NAMESPACE_OID, "hfim-gpt-part/" + zlib_hex(boot_image))

    entry = struct.pack(
        "<16s16sQQQ72s",
        guid_to_mixed_endian_bytes(BOOT_TYPE_GUID),
        guid_to_mixed_endian_bytes(part_guid),
        partition_start_lba,
        partition_end_lba,
        0,
        "HSS_BOOT".encode("utf-16-le").ljust(72, b"\x00"),
    )
    entries = entry + b"\x00" * (ENTRY_SIZE * (GPT_ENTRIES - 1))
    entries_crc = zlib.crc32(entries) & 0xFFFFFFFF

    def build_header(my_lba, other_lba, entries_start_lba):
        h = struct.pack(
            "<8sIIIIQQQQ16sQIII",
            b"EFI PART",
            0x00010000,
            92,
            0,
            0,
            my_lba,
            other_lba,
            partition_start_lba - 34 if partition_start_lba > 34 else 34,
            IMAGE_SECTORS - 34,
            guid_to_mixed_endian_bytes(disk_guid),
            entries_start_lba,
            GPT_ENTRIES,
            ENTRY_SIZE,
            entries_crc,
        )
        h = h.ljust(92, b"\x00")
        crc = zlib.crc32(h[:16] + b"\x00" * 4 + h[20:]) & 0xFFFFFFFF
        h = h[:16] + struct.pack("<I", crc) + h[20:]
        return h.ljust(SECTOR, b"\x00")

    primary_header = build_header(1, backup_header_lba, entries_lba)
    backup_header = build_header(backup_header_lba, 1, backup_entries_lba)

    protective_mbr = bytearray(SECTOR)
    protective_mbr[446] = 0x00
    protective_mbr[446 + 4] = 0xEE
    struct.pack_into("<I", protective_mbr, 446 + 8, 1)
    struct.pack_into("<I", protective_mbr, 446 + 12, min(IMAGE_SECTORS - 1, 0xFFFFFFFF))
    protective_mbr[510] = 0x55
    protective_mbr[511] = 0xAA

    # Seek over the gaps instead of writing zeros: the unwritten ranges
    # read back as zeros and stay sparse on disk, so a 4GiB image costs
    # a few hundred KB of disk and no 4GiB buffer in RAM.
    with open(out_path, "wb") as f:
        f.write(bytes(protective_mbr))
        f.write(primary_header)
        f.write(entries)
        f.seek(partition_start_lba * SECTOR)
        f.write(boot_image)
        f.seek(backup_entries_lba * SECTOR)
        f.write(entries)
        f.write(backup_header)
        f.truncate(IMAGE_SECTORS * SECTOR)

    print(f"wrote {out_path}: {IMAGE_SECTORS * SECTOR} bytes, "
          f"boot partition at LBA {partition_start_lba} ({partition_start_lba*SECTOR} bytes), "
          f"boot image {len(boot_image)} bytes")


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"usage: {sys.argv[0]} <boot_image.bin> <out.img>", file=sys.stderr)
        sys.exit(2)
    build_image(sys.argv[1], sys.argv[2])
