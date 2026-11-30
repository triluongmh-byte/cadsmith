"""Compile the build's firmware with arduino-cli, so a sketch that cannot build is caught before anyone flashes it.

The check only fails on errors in the sketch itself, such as a pin macro pins.h does not define. When it
cannot run (no arduino-cli, no core for the board, a library not installed, too slow) it is skipped and
says why, so a machine without the toolchain still builds. Results are cached on the firmware's text,
outside the projects folder, so an unchanged sketch is not compiled twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable

COMPILE_TIMEOUT = 150  # the whole build has 300 s; a first ESP32 compile takes about 30 s
SWITCH = "CADSMITH_FIRMWARE_CHECK"  # set to 0 to skip the check
MAX_OUTPUT_LINES = 30
MISSING_HEADER = re.compile(r"fatal error: ([\w./-]+\.h): No such file or directory")


def cache_root() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "cadsmith" / "firmware"


def _skipped(reason: str, fqbn: str | None) -> dict:
    return {"status": "skipped", "reason": reason, "fqbn": fqbn, "output": ""}


def _errors(output: str) -> str:
    """The compiler's error lines, or the tail when it printed none."""
    lines = output.splitlines()
    errors = [line for line in lines if "error" in line.lower()]
    return "\n".join((errors or lines)[-MAX_OUTPUT_LINES:])


def _installed_cores(cli: str, run: Callable) -> set[str] | None:
    try:
        done = run([cli, "core", "list", "--json"], capture_output=True, text=True, timeout=30)
        listed = json.loads(done.stdout or "{}")
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    platforms = listed.get("platforms", []) if isinstance(listed, dict) else listed
    return {p.get("id", "") for p in platforms if isinstance(p, dict)}


def compile_firmware(files: dict[str, str], fqbn: str | None, project: str, *, cache: Path | None = None,
                     workspace: Path | None = None, run: Callable = subprocess.run,
                     which: Callable = shutil.which) -> dict:
    """``{"status": "passed" | "failed" | "skipped", "reason", "fqbn", "output"}`` for the generated project."""
    if os.environ.get(SWITCH, "1").strip().lower() in ("0", "false", "no", "off"):
        return _skipped(f"turned off by {SWITCH}", fqbn)
    if not fqbn:
        return _skipped("arduino-cli has no board name for this board", fqbn)
    cli = which("arduino-cli")
    if cli is None:
        return _skipped("arduino-cli is not installed", fqbn)
    core = ":".join(fqbn.split(":")[:2])
    cores = _installed_cores(cli, run)
    if cores is not None and core not in cores:
        return _skipped(f"the {core} core is not installed: arduino-cli core install {core}", fqbn)

    root = cache or cache_root()
    digest = hashlib.sha256(fqbn.encode())
    for path in sorted(files):
        digest.update(f"\0{path}\0{files[path]}".encode())
    key = digest.hexdigest()[:20]
    saved = root / "results" / f"{key}.json"
    if saved.is_file():
        try:
            return json.loads(saved.read_text(encoding="utf-8"))
        except ValueError:
            pass

    # Projects build in parallel and two names can reduce to the same folder ("crab robot", "crab-robot."),
    # so the sketch folder is named by its content and the build folder by the project's own path.
    sketch = root / "sketches" / f"s{key}"
    place = hashlib.sha256(str(workspace or project).encode()).hexdigest()[:8]
    build = root / "build" / f"{re.sub(r'[^A-Za-z0-9_]+', '_', project).strip('_') or 'firmware'}_{place}"
    shutil.rmtree(sketch, ignore_errors=True)
    sketch.mkdir(parents=True)
    (sketch / f"{sketch.name}.ino").write_text("", encoding="utf-8")  # arduino-cli wants one; the code is in main.cpp
    for path, text in files.items():
        if path.endswith((".cpp", ".h", ".hpp", ".c")):
            (sketch / Path(path).name).write_text(text, encoding="utf-8")
    started = time.monotonic()
    try:
        done = run([cli, "compile", "-b", fqbn, "--build-path", str(build), str(sketch)],
                   capture_output=True, text=True, timeout=COMPILE_TIMEOUT)
    except subprocess.TimeoutExpired:
        return _skipped(f"compiling took over {COMPILE_TIMEOUT} s", fqbn)
    except OSError as error:
        return _skipped(f"arduino-cli could not run: {error}", fqbn)
    finally:
        shutil.rmtree(sketch, ignore_errors=True)  # the result is kept below; the build folder keeps the speed-up
    # Name files as the agent knows them (main.cpp:12), not by the cache folder they were compiled in.
    output = ((done.stdout or "") + (done.stderr or "")).replace(f"{sketch}{os.sep}", "").replace(f"{sketch}/", "")
    if done.returncode == 0:
        result = {"status": "passed", "reason": "", "fqbn": fqbn, "output": "",
                  "seconds": round(time.monotonic() - started, 1)}
    else:
        missing = [header for header in MISSING_HEADER.findall(output) if header != "pins.h"]
        if missing:
            return _skipped(f"library not installed for {missing[0]}: install it with arduino-cli lib install", fqbn)
        result = {"status": "failed", "reason": "the firmware does not compile", "fqbn": fqbn,
                  "output": _errors(output)}
    saved.parent.mkdir(parents=True, exist_ok=True)
    saved.write_text(json.dumps(result), encoding="utf-8")
    return result
