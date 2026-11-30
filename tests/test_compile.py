"""The build compiles its firmware: sketch errors fail it, a missing toolchain only skips it."""

import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from cadsmith.electronics import Wiring, check_wiring
from cadsmith.electronics.compile import COMPILE_TIMEOUT, compile_firmware
from cadsmith.electronics.firmware import FQBN, firmware_files
from cadsmith.web.server import describe_problems

C3 = FQBN["esp32_c3_supermini"]
FILES = {"src/main.cpp": '#include <Arduino.h>\n#include "pins.h"\nvoid setup() {}\nvoid loop() {}\n',
         "include/pins.h": "#pragma once\n#define PIN_TOUCH_A 3\n", "platformio.ini": "[env:x]\n"}


@pytest.fixture(autouse=True)
def _check_on(monkeypatch):
    monkeypatch.setenv("CADSMITH_FIRMWARE_CHECK", "1")


class FakeCli:
    """Stands in for arduino-cli: answers `core list`, and `compile` with the given result."""

    def __init__(self, compile_result=(0, "Sketch uses 1 bytes"), cores=("esp32:esp32",)):
        self.compile_result, self.cores, self.compiles = compile_result, cores, []

    def __call__(self, command, **kwargs):
        if command[1:3] == ["core", "list"]:
            return SimpleNamespace(returncode=0, stdout=json.dumps({"platforms": [{"id": c} for c in self.cores]}),
                                   stderr="")
        if isinstance(self.compile_result, Exception):
            raise self.compile_result
        self.compiles.append(command)
        self.listing = sorted(p.name for p in Path(command[-1]).iterdir())
        code, output = self.compile_result
        return SimpleNamespace(returncode=code, stdout="", stderr=output)


def check(fake, tmp_path, files=FILES, fqbn=C3):
    return compile_firmware(files, fqbn, "smart key", cache=tmp_path, run=fake, which=lambda _: "/bin/arduino-cli")


def test_a_clean_sketch_passes_and_is_not_compiled_twice(tmp_path):
    fake = FakeCli()
    assert check(fake, tmp_path)["status"] == "passed"
    assert check(fake, tmp_path)["status"] == "passed"
    assert len(fake.compiles) == 1
    command = fake.compiles[0]
    assert command[1:4] == ["compile", "-b", C3]
    sketch = Path(command[-1])
    assert fake.listing == ["main.cpp", "pins.h", f"{sketch.name}.ino"]
    assert not sketch.exists()  # cleared once compiled; the result is cached


def test_projects_whose_names_clash_compile_in_their_own_folders(tmp_path):
    fake = FakeCli()
    for project, workspace in (("crab robot", tmp_path / "a"), ("crab-robot.", tmp_path / "b")):
        compile_firmware({**FILES, "src/main.cpp": FILES["src/main.cpp"] + f"// {project}\n"}, C3, project,
                         cache=tmp_path, workspace=workspace, run=fake, which=lambda _: "/bin/arduino-cli")
    sketches = {command[-1] for command in fake.compiles}
    builds = {command[command.index("--build-path") + 1] for command in fake.compiles}
    assert len(sketches) == 2 and len(builds) == 2


def test_a_sketch_error_fails_with_the_compiler_lines(tmp_path):
    error = "main.cpp:5:11: error: 'PIN_TOUCH' was not declared in this scope; did you mean 'PIN_TOUCH_A'?"
    result = check(FakeCli((1, "Compiling sketch...\n" + error + "\nError during build: exit status 1")), tmp_path)
    assert result["status"] == "failed"
    assert "PIN_TOUCH" in result["output"] and "Compiling sketch" not in result["output"]
    report = {"ok": True, "parts": [], "fits": [], "firmware": {"compile": result}}
    assert "firmware: the firmware does not compile for esp32:esp32:esp32c3" in describe_problems(report)
    assert "did you mean 'PIN_TOUCH_A'" in describe_problems(report)


@pytest.mark.parametrize("fake, which, fqbn, reason", [
    (FakeCli(), lambda _: None, C3, "arduino-cli is not installed"),
    (FakeCli(cores=()), lambda _: "/bin/arduino-cli", C3, "core is not installed: arduino-cli core install esp32:esp32"),
    (FakeCli(), lambda _: "/bin/arduino-cli", None, "no board name"),
    (FakeCli((1, "main.cpp:3:10: fatal error: Adafruit_SSD1306.h: No such file or directory")),
     lambda _: "/bin/arduino-cli", C3, "library not installed for Adafruit_SSD1306.h"),
    (FakeCli(subprocess.TimeoutExpired("arduino-cli", COMPILE_TIMEOUT)), lambda _: "/bin/arduino-cli", C3,
     f"took over {COMPILE_TIMEOUT} s"),
])
def test_what_cannot_be_checked_here_is_skipped_not_failed(tmp_path, fake, which, fqbn, reason):
    result = compile_firmware(FILES, fqbn, "x", cache=tmp_path, run=fake, which=which)
    assert result["status"] == "skipped" and reason in result["reason"]
    assert describe_problems({"ok": True, "parts": [], "fits": [], "firmware": {"compile": result}}) == ""


def test_a_missing_pins_h_is_the_sketchs_fault(tmp_path):
    result = check(FakeCli((1, 'main.cpp:2:10: fatal error: pins.h: No such file or directory')), tmp_path)
    assert result["status"] == "failed"


def test_the_switch_turns_it_off(tmp_path, monkeypatch):
    monkeypatch.setenv("CADSMITH_FIRMWARE_CHECK", "0")
    fake = FakeCli()
    assert check(fake, tmp_path)["status"] == "skipped" and fake.compiles == []


def _has_esp32_core() -> bool:
    cli = shutil.which("arduino-cli")
    if cli is None:
        return False
    listed = subprocess.run([cli, "core", "list", "--json"], capture_output=True, text=True, timeout=30).stdout
    return any(p.get("id") == "esp32:esp32" for p in json.loads(listed or "{}").get("platforms", []))


@pytest.mark.skipif(not _has_esp32_core(), reason="needs arduino-cli with the esp32 core")
def test_real_compile_of_the_c3_starter_and_of_a_sketch_using_a_pin_pins_h_lacks(tmp_path):
    wiring = Wiring.from_spec({"mcu": "esp32_c3_supermini", "touch": "ttp223", "bank": "usb_power_bank"},
                              [("bank.+", "mcu.5V"), ("bank.-", "mcu.GND", "touch.GND"), ("mcu.3V3", "touch.VCC"),
                               ("mcu.GPIO3", "touch.OUT")])
    report = check_wiring(wiring)
    starter = firmware_files(wiring, report, "key")
    assert compile_firmware(starter, C3, "key", cache=tmp_path)["status"] == "passed"
    wrong = firmware_files(wiring, report, "key", sketch=(
        '#include <Arduino.h>\n#include "pins.h"\nvoid setup() { pinMode(PIN_TOUCH, INPUT); }\nvoid loop() {}\n'))
    result = compile_firmware(wrong, C3, "key", cache=tmp_path)
    assert result["status"] == "failed" and "PIN_TOUCH" in result["output"]
    assert "main.cpp:3:" in result["output"] and str(tmp_path) not in result["output"]
