"""The oldest macOS a set of Mach-O binaries can run on (the newest "minos" among them), read straight from their
LC_BUILD_VERSION / LC_VERSION_MIN_MACOSX load commands. Used by autostyle.spec to set the app's
LSMinimumSystemVersion honestly (so an older Mac gets macOS's clear "requires macOS N" message instead of a crash),
and by check_bundle.py to verify it. Pure standard library, so it also runs (and is tested) on Windows."""
import struct

FAT_MAGIC, FAT_MAGIC_64 = 0xCAFEBABE, 0xCAFEBABF
MH_MAGIC, MH_MAGIC_64 = 0xFEEDFACE, 0xFEEDFACF
LC_VERSION_MIN_MACOSX, LC_BUILD_VERSION = 0x24, 0x32
PLATFORM_MACOS = 1
CPU_TYPE_ARM64 = 0x0100000C


def _version(v):
    return (v >> 16, (v >> 8) & 0xFF)


def _thin_minos(f, off):
    """minos of the single-architecture Mach-O image starting at byte `off` of open file `f`, or None."""
    f.seek(off)
    head = f.read(32)
    if len(head) < 28:
        return None
    for endian in ("<", ">"):
        magic = struct.unpack_from(endian + "I", head)[0]
        if magic in (MH_MAGIC, MH_MAGIC_64):
            break
    else:
        return None
    ncmds, sizeofcmds = struct.unpack_from(endian + "II", head, 16)
    f.seek(off + (32 if magic == MH_MAGIC_64 else 28))
    cmds = f.read(min(sizeofcmds, 4 * 1024 * 1024))
    best, p = None, 0
    for _ in range(ncmds):
        if p + 8 > len(cmds):
            break
        cmd, size = struct.unpack_from(endian + "II", cmds, p)
        if cmd == LC_BUILD_VERSION and p + 16 <= len(cmds):
            platform, minos = struct.unpack_from(endian + "II", cmds, p + 8)
            if platform == PLATFORM_MACOS:
                best = max(best or (0, 0), _version(minos))
        elif cmd == LC_VERSION_MIN_MACOSX and p + 12 <= len(cmds):
            best = max(best or (0, 0), _version(struct.unpack_from(endian + "I", cmds, p + 8)[0]))
        if size < 8:
            break
        p += size
    return best


def file_minos(path):
    """(major, minor) of the macOS a Mach-O file needs (thin or universal; for a universal file, its arm64 slice when
    it has one), or None for anything that isn't a Mach-O file carrying that information."""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
            if len(head) < 8:
                return None
            magic = struct.unpack_from(">I", head)[0]
            if magic not in (FAT_MAGIC, FAT_MAGIC_64):
                return _thin_minos(f, 0)
            n = min(struct.unpack_from(">I", head, 4)[0], 32)
            entry = 20 if magic == FAT_MAGIC else 32
            table = f.read(n * entry)
            slices = []
            for i in range(n):
                if len(table) < (i + 1) * entry:
                    break
                if magic == FAT_MAGIC:
                    cpu, _sub, off, _size, _align = struct.unpack_from(">iiIII", table, i * entry)
                else:
                    cpu, _sub, off, _size, _align, _res = struct.unpack_from(">iiQQII", table, i * entry)
                slices.append((cpu & 0xFFFFFFFF, off))
            arm = [off for cpu, off in slices if cpu == CPU_TYPE_ARM64]
            found = [m for m in (_thin_minos(f, off) for off in (arm or [off for _c, off in slices])) if m]
            return max(found) if found else None
    except (OSError, struct.error):
        return None


def minimum_macos(paths, floor=(11, 0)):
    """('major.minor', [files that set it]): the newest minos among the files, at least `floor`."""
    best, why = tuple(floor), []
    for path in paths:
        m = file_minos(path)
        if m is None:
            continue
        if m > best:
            best, why = m, [path]
        elif m == best and m > tuple(floor):
            why.append(path)
    return f"{best[0]}.{best[1]}", why


def parse_version(text):
    parts = [int(x) for x in str(text).split(".")[:2] if x.isdigit()]
    return tuple(parts + [0] * (2 - len(parts)))
