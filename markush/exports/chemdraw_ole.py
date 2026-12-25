"""Pack and read the ChemDraw CONTENTS stream in an OLE compound file."""

import struct
from uuid import UUID

from .cdx_codec import CDX_END_OBJECT, CDX_HEADER, CDX_OBJ_DOCUMENT

CHEMDRAW_OLE_PROGID = "ChemDraw.Document.6.0"
CHEMDRAW_OLE_CLSID = UUID("41BA6D21-A02E-11CE-8FD9-0020AFD1F20C").bytes_le
CHEMDRAW_USER_TYPE = "CS ChemDraw Drawing"


def read_cdx_stream(content):
    """Follow the CFB v3 CONTENTS directory entry, including after Word reorders sectors.

    This reader is intentionally limited to MarkushLab's flat, three-stream
    ChemDraw storages. Never scan unused sectors for an apparent CDX header.
    """
    error = "Word 中的 ChemDraw 对象缺少完整的结构数据流。"
    end = 0xFFFFFFFE
    if (
        len(content) < 1024
        or len(content) % 512
        or content[:8] != bytes.fromhex("d0cf11e0a1b11ae1")
        or struct.unpack_from("<4H", content, 26) != (3, 0xFFFE, 9, 6)
    ):
        raise ValueError(error)
    count, directory, _, cutoff, mini_start, mini_count = struct.unpack_from("<6I", content, 44)
    if not 1 <= count <= 109 or cutoff != 4096:
        raise ValueError(error)

    def sector(i):
        if i >= len(content) // 512 - 1:
            raise ValueError(error)
        return content[(i + 1) * 512 : (i + 2) * 512]

    fat = struct.unpack(
        f"<{count * 128}I",
        b"".join(sector(i) for i in struct.unpack_from(f"<{count}I", content, 76)),
    )

    def chain(start, size, links=fat, pool=None):
        unit = 512 if pool is None else 64
        if size > len(content):
            raise ValueError(error)
        result = bytearray()
        while len(result) < size:
            if start >= len(links) or (pool is not None and (start + 1) * unit > len(pool)):
                raise ValueError(error)
            result.extend(sector(start) if pool is None else pool[start * unit : (start + 1) * unit])
            start = links[start]
        if start != end:
            raise ValueError(error)
        return bytes(result[:size])

    entries = chain(directory, 512)
    if entries[66] != 5 or entries[80:96] != CHEMDRAW_OLE_CLSID:
        raise ValueError(error)
    targets = [
        i
        for i in (128, 256, 384)
        if entries[i : i + 18] == "CONTENTS\0".encode("utf-16le")
        and entries[i + 64 : i + 67] == b"\x12\0\x02"
    ]
    if len(targets) != 1:
        raise ValueError(error)
    start, size = struct.unpack_from("<IQ", entries, targets[0] + 116)
    if size >= cutoff:
        cdx = chain(start, size)
    else:
        mini = chain(mini_start, mini_count * 512)
        pool = chain(*struct.unpack_from("<IQ", entries, 116))
        cdx = chain(start, size, struct.unpack(f"<{len(mini) // 4}I", mini), pool)
    if not cdx.startswith(CDX_HEADER + struct.pack("<H", CDX_OBJ_DOCUMENT)) or not cdx.endswith(
        CDX_END_OBJECT
    ):
        raise ValueError(error)
    return cdx


def _cfbf_dir_entry(
    name,
    obj_type,
    color,
    left_id,
    right_id,
    child_id,
    start_sector,
    size,
    clsid=b"\x00" * 16,
):
    encoded = name.encode("utf-16le") + b"\x00\x00"
    if len(encoded) > 64:
        raise ValueError("OLE stream name exceeds 31 characters.")
    return (
        encoded.ljust(64, b"\x00")
        + struct.pack("<HBBIII", len(encoded), obj_type, color, left_id, right_id, child_id)
        + clsid
        + struct.pack("<IQQIQ", 0, 0, 0, start_sector, size)
    )


def _compobj_stream():
    def ansi_field(text):
        raw = text.encode("ascii") + b"\x00"
        return struct.pack("<I", len(raw)) + raw

    def utf16_field(text):
        raw = text.encode("utf-16le") + b"\x00\x00"
        return struct.pack("<I", len(raw)) + raw

    return (
        struct.pack("<HHII", 0x0001, 0xFFFE, 0x00000A03, 0xFFFFFFFF)
        + CHEMDRAW_OLE_CLSID
        + ansi_field(CHEMDRAW_USER_TYPE)
        + struct.pack("<I", 0)
        + ansi_field(CHEMDRAW_OLE_PROGID)
        + struct.pack("<I", 0x71B239F4)
        + utf16_field(CHEMDRAW_USER_TYPE)
        + struct.pack("<I", 0)
        + utf16_field(CHEMDRAW_OLE_PROGID)
    )


def pack_chemdraw_ole(cdx_bytes):
    """Wrap binary CDX bytes in an OLE2 Compound File (CFBF v3) for ChemDraw.Document.6.0."""
    sector_size = 512
    mini_sector_size = 64
    mini_cutoff = 4096
    freesect = 0xFFFFFFFF
    endofchain = 0xFFFFFFFE
    fatsect = 0xFFFFFFFD
    nostream = 0xFFFFFFFF

    ole_stream = struct.pack("<IIIII", 0x02000001, 0, 0, 0, 0)
    compobj_stream = _compobj_stream()
    streams = (
        ("\x01Ole", ole_stream),
        ("\x01CompObj", compobj_stream),
        ("CONTENTS", cdx_bytes),
    )

    mini_chunks = []
    minifat = []
    stream_meta = {}
    for name, payload in streams:
        if len(payload) < mini_cutoff:
            if not payload:
                stream_meta[name] = (endofchain, 0)
                continue
            start_mini = len(minifat)
            count = (len(payload) + mini_sector_size - 1) // mini_sector_size
            padded = payload.ljust(count * mini_sector_size, b"\x00")
            mini_chunks.append(padded)
            for idx in range(count):
                minifat.append(start_mini + idx + 1 if idx + 1 < count else endofchain)
            stream_meta[name] = (start_mini, len(payload))

    sectors = [b"\x00" * sector_size]  # Sector 0 reserved for Directory entries.
    fat = [endofchain]

    def alloc_chain(raw):
        if not raw:
            return endofchain
        start = len(sectors)
        count = (len(raw) + sector_size - 1) // sector_size
        padded = raw.ljust(count * sector_size, b"\x00")
        for idx in range(count):
            sectors.append(padded[idx * sector_size : (idx + 1) * sector_size])
            fat.append(start + idx + 1 if idx + 1 < count else endofchain)
        return start

    mini_stream_bytes = b"".join(mini_chunks)
    root_start = alloc_chain(mini_stream_bytes)

    if minifat:
        minifat_count = (len(minifat) + 127) // 128
        padded_minifat = minifat + [freesect] * (minifat_count * 128 - len(minifat))
        minifat_bytes = struct.pack(f"<{len(padded_minifat)}I", *padded_minifat)
        minifat_start = alloc_chain(minifat_bytes)
    else:
        minifat_start = endofchain
        minifat_count = 0

    for name, payload in streams:
        if len(payload) >= mini_cutoff:
            stream_meta[name] = (alloc_chain(payload), len(payload))

    num_fat = 1
    while num_fat * 128 < len(fat) + num_fat:
        num_fat += 1
    if num_fat > 109:
        raise ValueError("ChemDraw 对象体积超出单个 OLE 容器限制。")
    fat_sector_ids = [len(sectors) + i for i in range(num_fat)]
    fat.extend([fatsect] * num_fat)
    fat.extend([freesect] * (num_fat * 128 - len(fat)))
    fat_bytes = struct.pack(f"<{len(fat)}I", *fat)
    for i in range(num_fat):
        sectors.append(fat_bytes[i * sector_size : (i + 1) * sector_size])

    # CFBF directory RB-tree order (length first, then uppercase UTF-16LE):
    # '\x01Ole' (1) < '\x01CompObj' (2, root) < 'CONTENTS' (3)
    ole_start, ole_size = stream_meta["\x01Ole"]
    comp_start, comp_size = stream_meta["\x01CompObj"]
    cnt_start, cnt_size = stream_meta["CONTENTS"]
    sectors[0] = b"".join(
        (
            _cfbf_dir_entry(
                "Root Entry",
                5,
                1,
                nostream,
                nostream,
                2,
                root_start,
                len(mini_stream_bytes),
                clsid=CHEMDRAW_OLE_CLSID,
            ),
            _cfbf_dir_entry("\x01Ole", 2, 0, nostream, nostream, nostream, ole_start, ole_size),
            _cfbf_dir_entry("\x01CompObj", 2, 1, 1, 3, nostream, comp_start, comp_size),
            _cfbf_dir_entry("CONTENTS", 2, 0, nostream, nostream, nostream, cnt_start, cnt_size),
        )
    )

    difat = fat_sector_ids + [freesect] * (109 - num_fat)
    header = (
        b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
        + b"\x00" * 16
        + struct.pack("<HHHHH", 0x003E, 0x0003, 0xFFFE, 9, 6)
        + b"\x00" * 6
        + struct.pack(
            "<IIIIIIIII",
            0,
            num_fat,
            0,
            0,
            mini_cutoff,
            minifat_start,
            minifat_count,
            endofchain,
            0,
        )
        + struct.pack("<109I", *difat)
    )
    return header + b"".join(sectors)
