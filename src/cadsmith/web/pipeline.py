"""Build one version of the workspace model. Runs in its own process, since model files are code."""

from __future__ import annotations

import json
import os
import re
import shutil
import sys
import time
import traceback
import zipfile
from pathlib import Path

import cadquery as cq

from cadsmith.bambu3mf import prepare, write_bambu_3mf
from cadsmith.electronics import check_wiring
from cadsmith.electronics.compile import compile_firmware
from cadsmith.electronics.firmware import BOARDS, FQBN, firmware_files
from cadsmith.drawing import assembly_sheet, part_sheet
from cadsmith.export import export_part
from cadsmith.fit import check_fits
from cadsmith.loader import load_model
from cadsmith.mesh import tessellate
from cadsmith.plates import arrange, get_printer
from cadsmith.printability import check_part
from cadsmith.render import render_preview

MODEL_FILE = "model.py"
PLATES_FILE = "plates.3mf"
REPORT_FILE = "report.json"
#: One line per build step, "<processor seconds>\t<clock seconds>\t<step>", so a build that runs out of time
#: can say where it went. Processor time is what the build itself used, however busy the computer is.
PROGRESS_FILE = "progress.txt"
#: Set by the studio: the processor seconds the build may use before the system stops it.
CPU_LIMIT = "CADSMITH_BUILD_CPU"
PREVIEW_FILE = "preview.png"
DRAWING_FILE = "drawing.svg"
FIRMWARE_ZIP = "firmware.zip"
#: The project's own sketch; without it the firmware is a starter that tests the wiring.
SKETCH_FILE = "firmware/main.cpp"
#: The check of a bought part: nothing to print, so nothing to fail.
NOT_PRINTED = {"passed": True, "errors": [], "warnings": [], "needs_support": False, "chosen": None, "orientations": []}


def _bounds(shape) -> list[float]:
    box = shape.BoundingBox()
    return [round(box.xlen, 2), round(box.ylen, 2), round(box.zlen, 2)]


class Progress:
    """Notes each step of the build as it starts."""

    def __init__(self, out: Path):
        self.file, self.started = out / PROGRESS_FILE, time.monotonic()
        self.file.write_text("", encoding="utf-8")

    def __call__(self, step: str) -> None:
        with self.file.open("a", encoding="utf-8") as handle:
            handle.write(f"{time.process_time():.1f}\t{time.monotonic() - self.started:.1f}\t{step}\n")


def limit_cpu() -> None:
    """Have the system stop this process once it has used the studio's processor budget (SIGXCPU)."""
    seconds = os.environ.get(CPU_LIMIT, "")
    if not seconds.isdigit():
        return
    try:
        import resource
    except ImportError:  # Windows: the studio's clock timeout is the only limit
        return
    resource.setrlimit(resource.RLIMIT_CPU, (int(seconds), int(seconds) + 30))


def _write_preview(model, out: Path) -> str | None:
    """Draw the sheet the agent reviews. The build is still good if this fails."""
    try:
        bought = tuple(index for index, part in enumerate(model.parts) if part.bought)
        render_preview([tessellate(part.shape) for part in model.parts], out / PREVIEW_FILE, bought=bought)
    except Exception:
        return None
    return PREVIEW_FILE


def _write_drawings(model, out: Path, name: str, version: int, step=lambda _: None) -> list[dict]:
    """Technical drawing sheets: the assembly, then each printed part. Any that fail are left out."""
    printed = model.printed
    sheets = [("assembly", None, DRAWING_FILE)] if len(model.parts) > 1 else []
    sheets += [(part.name, part, f"drawing.{part.name}.svg") for part in printed]
    done = []
    for index, (label, part, file) in enumerate(sheets, start=1):
        number = f"{index}/{len(sheets)}"
        step(f"drawing the sheet of {label}")
        try:
            text = (assembly_sheet(model, name, f"v{version}", number) if part is None
                    else part_sheet(part, name, f"v{version}", number))
        except Exception:
            continue
        (out / file).write_text(text, encoding="utf-8")
        done.append({"name": label, "file": file})
    return done


def _wiring_and_firmware(model, workspace: Path, out: Path, name: str) -> tuple[dict | None, dict | None]:
    """The wiring check, and the PlatformIO project for the wired board zipped into the build."""
    if model.wiring is None:
        return None, None
    checked = check_wiring(model.wiring)
    sketch_path = workspace / SKETCH_FILE
    sketch = sketch_path.read_text(encoding="utf-8") if sketch_path.is_file() else None
    files = firmware_files(model.wiring, checked, name, sketch)
    if not files:
        return checked.to_dict(), None
    folder = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_") or "firmware"
    with zipfile.ZipFile(out / FIRMWARE_ZIP, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, text in files.items():
            archive.writestr(f"{folder}/{path}", text)
    board = next(d for d in model.wiring.devices.values() if d.kind in BOARDS)
    compiled = compile_firmware(files, FQBN.get(board.kind), name, workspace=workspace)
    return checked.to_dict(), {"board": board.title, "fqbn": FQBN.get(board.kind), "custom": sketch is not None,
                               "compile": compiled, "zip": FIRMWARE_ZIP,
                               "files": [{"path": path, "text": text} for path, text in files.items()]}


def build_version(workspace: Path, version: int, printer_name: str, name: str | None = None) -> dict:
    """Export, check and arrange the model into ``builds/v<version>``; returns the report."""
    out = workspace / "builds" / f"v{version}"
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(workspace / MODEL_FILE, out / MODEL_FILE)
    printer = get_printer(printer_name)
    name = name or workspace.name
    bed = (printer.width, printer.depth, printer.height)
    step = Progress(out)
    step("running model.py")
    model = load_model(workspace / MODEL_FILE)
    parts = []
    for part in model.parts:
        step(f"exporting {part.name}")
        export_part(part.shape, part.name, out)
        if part.bought:
            check = dict(NOT_PRINTED)
        else:
            step(f"checking how {part.name} prints")
            check = check_part(part.name, part.shape, bed=bed, down=part.down).to_dict()
        parts.append({"name": part.name, "quantity": part.quantity, "bought": part.bought, "label": part.label, "size": _bounds(part.shape),
                      "check": check})
    step("checking the fits")
    fits = [result.to_dict() for result in check_fits(model)]
    step("checking the wiring and compiling the firmware")
    wiring, firmware = _wiring_and_firmware(model, workspace, out, name)
    plates, plate_error = [], None
    step("arranging the plates")
    try:
        arranged = arrange([item for item in prepare(model, printer)], printer, project=name)
        write_bambu_3mf(arranged, printer, out / PLATES_FILE)
        plates = [{"name": plate.name,
                   "parts": [{"name": p.item.name, "x": p.x, "y": p.y, "width": p.item.width, "depth": p.item.depth}
                             for p in plate.placements]}
                  for plate in arranged]
    except ValueError as error:
        plate_error = str(error)
    step("drawing the preview")
    preview = _write_preview(model, out)
    drawings = _write_drawings(model, out, name, version, step)
    step("done")
    assembled = cq.Compound.makeCompound([part.shape for part in model.parts])
    passed = (all(part["check"]["passed"] for part in parts) and all(fit["passed"] for fit in fits)
              and plate_error is None and (wiring is None or wiring["passed"])
              and (firmware is None or firmware["compile"]["status"] != "failed"))
    return {"ok": True, "version": version, "passed": passed, "project": name, "parts": parts, "fits": fits,
            "wiring": wiring, "firmware": firmware, "size": _bounds(assembled), "preview": preview, "drawings": drawings,
            "plates": plates, "plate_error": plate_error, "printer": printer.name,
            "bed": {"width": printer.width, "depth": printer.depth, "exclude": [list(z) for z in printer.exclude]}}


def main(argv: list[str]) -> int:
    workspace, version, printer, name = Path(argv[0]), int(argv[1]), argv[2], argv[3]
    limit_cpu()
    try:
        report = build_version(workspace, version, printer, name)
    except Exception:  # a model file can raise anything; the report carries it back to the agent
        report = {"ok": False, "version": version, "passed": False, "error": traceback.format_exc(limit=6)[-3000:]}
    out = workspace / "builds" / f"v{version}"
    out.mkdir(parents=True, exist_ok=True)
    (out / REPORT_FILE).write_text(json.dumps(report), encoding="utf-8")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
