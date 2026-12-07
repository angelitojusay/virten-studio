"""packaging/macos_min.py and check_bundle's macOS-minimum gate, on hand-made Mach-O files (runs on Windows too).

    .venv\\Scripts\\python.exe tests\\test_macos_min.py"""
import os
import plistlib
import struct
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, os.path.join(ROOT, "packaging"))
import check_bundle  # noqa: E402
import macos_min  # noqa: E402

CPU_X86_64, CPU_ARM64 = 0x01000007, 0x0100000C


def ver(major, minor=0):
    return (major << 16) | (minor << 8)


def thin(cpu=CPU_ARM64, build=None, vmin=None, platform=1, big_endian=False):
    """A minimal 64-bit Mach-O image: header + LC_UUID-like filler + LC_BUILD_VERSION / LC_VERSION_MIN_MACOSX."""
    e = ">" if big_endian else "<"
    cmds = struct.pack(e + "II", 0x1B, 24) + bytes(16)  # LC_UUID (filler, skipped)
    if build is not None:
        cmds += struct.pack(e + "IIIIII", 0x32, 24, platform, build, ver(26, 2), 0)  # sdk differs from minos
    if vmin is not None:
        cmds += struct.pack(e + "IIII", 0x24, 16, vmin, ver(26, 2))
    ncmds = 1 + (build is not None) + (vmin is not None)
    return struct.pack(e + "IiiIIIII", 0xFEEDFACF, cpu, 0, 8, ncmds, len(cmds), 0, 0) + cmds


def fat(*slices):
    """Universal binary from (cpu, image) pairs, 4 KB aligned."""
    out = struct.pack(">II", 0xCAFEBABE, len(slices))
    offs, off = [], 4096
    for cpu, img in slices:
        offs.append(off)
        off += (len(img) + 4095) // 4096 * 4096
    for (cpu, img), o in zip(slices, offs):
        out += struct.pack(">iiIII", cpu, 3, o, len(img), 12)
    body = bytearray(off)
    body[:len(out)] = out
    for (cpu, img), o in zip(slices, offs):
        body[o:o + len(img)] = img
    return bytes(body)


def write(d, name, data):
    p = os.path.join(d, name)
    os.makedirs(os.path.dirname(p), exist_ok=True)
    with open(p, "wb") as f:
        f.write(data)
    return p


def make_app(d, claimed, libs):
    app = os.path.join(d, "Virten Studio.app")
    os.makedirs(os.path.join(app, "Contents", "MacOS"), exist_ok=True)
    with open(os.path.join(app, "Contents", "Info.plist"), "wb") as f:
        plistlib.dump({"CFBundleName": "Virten Studio", "LSMinimumSystemVersion": claimed}, f)
    for rel, data in libs.items():
        write(app, rel, data)
    return app


def test_thin_and_fat():
    with tempfile.TemporaryDirectory() as d:
        assert macos_min.file_minos(write(d, "a.dylib", thin(build=ver(15)))) == (15, 0)
        assert macos_min.file_minos(write(d, "b.so", thin(build=ver(13, 3)))) == (13, 3)
        assert macos_min.file_minos(write(d, "c.dylib", thin(vmin=ver(10, 13)))) == (10, 13)
        assert macos_min.file_minos(write(d, "be.dylib", thin(build=ver(12), big_endian=True))) == (12, 0)
        # iOS / Mac Catalyst build versions don't count; no version information at all -> None
        assert macos_min.file_minos(write(d, "ios.dylib", thin(build=ver(17), platform=2))) is None
        assert macos_min.file_minos(write(d, "none.dylib", thin())) is None
        # universal: the arm64 slice decides (Virten Studio runs on Apple Silicon only)
        uni = fat((CPU_X86_64, thin(CPU_X86_64, build=ver(10, 13))), (CPU_ARM64, thin(CPU_ARM64, build=ver(14))))
        assert macos_min.file_minos(write(d, "uni.so", uni)) == (14, 0)
        uni_x86 = fat((CPU_X86_64, thin(CPU_X86_64, build=ver(12))))
        assert macos_min.file_minos(write(d, "x86.so", uni_x86)) == (12, 0)
        # not Mach-O / tiny / missing
        assert macos_min.file_minos(write(d, "x.py", b"print('hi')\n" * 10)) is None
        assert macos_min.file_minos(write(d, "tiny", b"\xcf\xfa")) is None
        assert macos_min.file_minos(os.path.join(d, "missing.dylib")) is None
        # a truncated universal file doesn't raise
        assert macos_min.file_minos(write(d, "trunc.so", uni[:30])) is None


def test_minimum_macos():
    with tempfile.TemporaryDirectory() as d:
        a = write(d, "a.dylib", thin(build=ver(13)))
        b = write(d, "b.dylib", thin(build=ver(14)))
        c = write(d, "c.dylib", thin(build=ver(14)))
        old = write(d, "old.dylib", thin(build=ver(10, 9)))
        need, why = macos_min.minimum_macos([a, b, old, c])
        assert need == "14.0" and sorted(why) == sorted([b, c]), (need, why)
        assert macos_min.minimum_macos([old]) == ("11.0", [])  # the floor
        assert macos_min.minimum_macos([]) == ("11.0", [])
        assert macos_min.parse_version("14.0") == (14, 0) and macos_min.parse_version("15") == (15, 0)
        assert macos_min.parse_version("") == (0, 0)


def test_check_bundle_gate():
    with tempfile.TemporaryDirectory() as d:
        libs = {"Contents/Frameworks/cv2/cv2.abi3.so": thin(build=ver(15)),
                "Contents/Frameworks/libz.dylib": thin(build=ver(11))}
        app = make_app(d, "11.0", libs)
        problems = check_bundle.check_macos_minimum(app)
        assert len(problems) == 1 and "needs macOS 15.0" in problems[0] and "cv2.abi3.so" in problems[0], problems
    with tempfile.TemporaryDirectory() as d:
        assert check_bundle.check_macos_minimum(make_app(d, "15.0", libs)) == []
    with tempfile.TemporaryDirectory() as d:
        assert check_bundle.check_macos_minimum(make_app(d, "26.1", libs)) == []  # claiming newer is allowed
    with tempfile.TemporaryDirectory() as d:  # the parser can't read anything: fail rather than pass silently
        problems = check_bundle.check_macos_minimum(make_app(d, "11.0", {"Contents/Frameworks/x.dylib": b"junk" * 9}))
        assert len(problems) == 1 and "Couldn't read" in problems[0], problems
    with tempfile.TemporaryDirectory() as d:  # a Windows build folder: nothing to check
        os.makedirs(os.path.join(d, "Virten Studio", "_internal"))
        assert check_bundle.check_macos_minimum(os.path.join(d, "Virten Studio")) == []


def test_spec_uses_it():
    with open(os.path.join(ROOT, "packaging", "autostyle.spec"), encoding="utf-8") as f:
        spec = f.read()
    assert '"LSMinimumSystemVersion": MIN_MACOS' in spec and "minimum_macos(" in spec
    with open(os.path.join(ROOT, "packaging", "constraints.txt"), encoding="utf-8") as f:
        assert "opencv-contrib-python==5.0.0.93" in f.read()


if __name__ == "__main__":
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_") and callable(v)]
    for t in tests:
        t()
        print("ok ", t.__name__)
    print(f"{len(tests)} passed")
