"""Exercise the packaged Linux executable without opening a desktop window."""

import os
from pathlib import Path
import subprocess
import sys
import tempfile
from urllib.parse import unquote_to_bytes


def run(*args, success=True):
    result = subprocess.run([sys.argv[1], *args], capture_output=True, timeout=60)
    if (result.returncode == 0) != success:
        raise RuntimeError(f"exit {result.returncode}: {result.stderr.decode(errors='replace')}")
    return result.stdout


def check(root):
    modules = root / "node_modules"
    modules.mkdir()
    (root / "package.json").write_text("{}")
    # Random content avoids misleading allocation totals on compressed filesystems.
    data = modules / "large file"
    data.write_bytes(os.urandom(2 * 1024**2))
    (modules / "second name").hardlink_to(data)
    (root / "loop").symlink_to(root, target_is_directory=True)
    with (root / "sparse").open("wb") as file:
        file.truncate(1024**3)

    summary = run(root, "--time").decode()
    print(summary, end="")
    if "0 private, 2 MB, 2 MB bloat in 1 items" not in summary or "\t1\tnode_modules" not in summary:
        raise RuntimeError("Expected one cleanup candidate and one allocation")
    run(root / "missing", "--time", success=False)

    stream = run("--stream-scan", root)
    lines = [line.split(b"	") for line in stream.splitlines()]
    if len(lines) < 3:
        raise RuntimeError("Scan stream did not contain a header, records and an END summary")
    header, end = lines[0], lines[-1]
    if len(header) != 7 or header[0] != b"LEECH-STREAM 1" or unquote_to_bytes(header[1]) != os.fsencode(root):
        raise RuntimeError(f"Unexpected stream header: {header!r}")
    # The large file has two names but one allocation. Small files and the
    # symlink can also occupy blocks, depending on the filesystem.
    allocated = sum(path.lstat().st_blocks * 512 for path in (data, root / "package.json", root / "loop", root / "sparse"))
    if len(end) != 6 or end[0] != b"END" or int(end[1]) != allocated or end[2:5] != [b"5", b"0", b"0"]:
        raise RuntimeError(f"Unexpected stream summary: {end!r}")
    if not any(line[0] == b"N" and line[-1] == b"large%20file" for line in lines[1:-1]):
        raise RuntimeError("Missing escaped fixture filename in stream")
    run("--stream-scan", root / "missing", success=False)
    run("--stream-scan", success=False)
    print(f"Streamed {len(lines)} records ({int(end[1])} allocated bytes)")

    # Exactly one BGRA frame; sample the map itself so sidebar text cannot
    # make a blank or unpainted map pass the check.
    pixels = run(root, "--render", "1", "1.03", "100")
    width, height = 2880, 1800
    if len(pixels) != width * height * 4:
        raise RuntimeError(f"Unexpected frame size: {len(pixels)} bytes")
    red = 0
    for y in range(200, 1500, 20):
        for x in range(100, 1800, 20):
            offset = 4 * (y * width + x)
            b, g, r, a = pixels[offset:offset + 4]
            if a > 128 and r > 80 and r > 2 * max(b, g):
                red += 1
    if red < 100:
        raise RuntimeError(f"Missing red cleanup tile: {red} samples")
    print(f"Rendered {width}x{height} with {red} red samples")


with tempfile.TemporaryDirectory(prefix="leech smoke ") as directory:
    check(Path(directory))
