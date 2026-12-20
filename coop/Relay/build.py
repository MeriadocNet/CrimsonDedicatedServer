# SPDX-License-Identifier: GPL-3.0-only
"""Prepare a minimal private source tree, test on loopback, and package a win-x64 relay."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
PATCH = HERE.parent / "HostKit/multi"
COMMON = ("relay.h", "relay.cpp", "relay_transport.h", "relay_transport.cpp",
          "transport.h", "room_code.h", "room_code.cpp", "udp.h", "udp.cpp", "clock.h")
NOTICES = ("LICENSE", "CREDITS.md", "THIRD-PARTY-NOTICES.txt")
RELAY = ("CMakeLists.txt", "binding.h", "main.cpp", "loopback.cpp", "BUILD.md")


def prepare(base, source):
    sys.path.insert(0, str(PATCH))
    import relay8
    directory = base / "cdmp"
    common = directory / "src/common"
    common.mkdir(parents=True)
    for name in COMMON:
        shutil.copyfile(source / "src/common" / name, common / name)
    for name in NOTICES:
        shutil.copyfile(source / name, directory / name)
    relay8.apply(directory)
    return directory


def build(base, source, load=False):
    generated = prepare(base, source)
    output = base / "build"
    subprocess.run(["cmake", "-S", str(HERE), "-B", str(output), "-G", "Visual Studio 17 2022",
                    "-A", "x64", "-DRELAY_TESTS=ON", f"-DCDMP_SOURCE={generated}",
                    f"-DRELAY_LOAD_TESTS={'ON' if load else 'OFF'}"], check=True)
    subprocess.run(["cmake", "--build", str(output), "--config", "RelWithDebInfo", "--parallel", "4"], check=True)
    subprocess.run(["ctest", "--test-dir", str(output), "-C", "RelWithDebInfo",
                    "--verbose" if load else "--output-on-failure"], check=True)
    executable = output / "RelWithDebInfo/CoopRelay.exe"
    digest = hashlib.sha256(executable.read_bytes()).hexdigest()
    archive = base / "CoopRelay-source.zip"
    with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=9) as bundle:
        for name in RELAY:
            bundle.write(HERE / name, f"Relay/{name}")
        for name in COMMON:
            bundle.write(generated / "src/common" / name, f"cdmp/src/common/{name}")
        for name in NOTICES:
            bundle.write(generated / name, f"cdmp/{name}")
        bundle.write(PATCH / "relay8.py", "changes/relay8.py")
    with ZipFile(archive) as bundle:
        if bundle.testzip() is not None:
            raise RuntimeError("Invalid source archive")
    archive.replace(HERE / archive.name)
    executable.replace(HERE / executable.name)
    if hashlib.sha256((HERE / executable.name).read_bytes()).hexdigest() != digest:
        raise RuntimeError("Installed executable digest mismatch")
    receipt = base / "relay.sha256"
    receipt.write_bytes((digest + "\n").encode("ascii"))
    receipt.replace(HERE / receipt.name)
    print("CoopRelay SHA-256", digest)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=HERE.parents[1] / ".work/cdmp-4090")
    parser.add_argument("--load", action="store_true", help="Run sustained and peak seventeen-endpoint load tests")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(dir=HERE, prefix="build-") as temporary:
        build(Path(temporary), args.source.resolve(strict=True), args.load)
