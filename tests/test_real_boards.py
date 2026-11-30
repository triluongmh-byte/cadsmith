"""The ESP32-C3 Super Mini, WS2812B and TTP223 are wired, checked and given firmware as what they are."""

import re
from pathlib import Path

from cadsmith.electronics import KINDS, Wiring, check_wiring
from cadsmith.electronics.firmware import BOARDS, FQBN, firmware_files

# The smart key as built: a C3 Super Mini on a 5 V boost, OLED and IMU on I2C, touch pad and one RGB LED.
KEY = {"mcu": "esp32_c3_supermini", "oled": "ssd1306", "imu": "mpu6050", "touch": "ttp223", "led": "ws2812b",
       "charger": "usb_power_bank"}
KEY_WIRES = [("charger.+", "mcu.5V", "led.5V"), ("charger.-", "mcu.GND", "oled.GND", "imu.GND", "touch.GND", "led.GND"),
             ("mcu.3V3", "oled.VCC", "imu.VCC", "touch.VCC"), ("mcu.GPIO5", "oled.SDA", "imu.SDA"),
             ("mcu.GPIO4", "oled.SCL", "imu.SCL"), ("mcu.GPIO3", "touch.OUT"), ("mcu.GPIO2", "led.DIN")]
GUIDE = Path(__file__).resolve().parents[1] / "src" / "cadsmith" / "web" / "design_guide.md"


def key(devices=KEY, wires=KEY_WIRES):
    wiring = Wiring.from_spec(devices, wires)
    return wiring, check_wiring(wiring)


def test_the_smart_key_checks_clean_with_the_led_on_a_strapping_pin_flagged():
    _, report = key()
    assert report.errors == []
    assert any("mcu.GPIO2" in warning and "strapping" in warning for warning in report.warnings)


def test_its_firmware_targets_the_c3_with_serial_over_usb():
    wiring, report = key()
    files = firmware_files(wiring, report, "smart key")
    ini, pins = files["platformio.ini"], files["include/pins.h"]
    assert "board = esp32-c3-devkitm-1" in ini and "-DARDUINO_USB_CDC_ON_BOOT=1" in ini
    assert "adafruit/Adafruit NeoPixel" in ini and "ESP32Servo" not in ini
    assert "// Board: ESP32-C3 Super Mini" in pins
    assert re.search(r"#define PIN_LED_DIN\s+2\b", pins) and re.search(r"#define PIN_TOUCH_OUT\s+3\b", pins)
    assert FQBN["esp32_c3_supermini"] == "esp32:esp32:esp32c3:CDCOnBoot=cdc"


def test_the_starter_lights_the_leds_and_reports_the_touch_pad():
    wiring, report = key({**KEY, "led": {"kind": "ws2812b", "count": 8}})
    starter = firmware_files(wiring, report, "smart key")["src/main.cpp"]
    assert "Adafruit_NeoPixel led(8, PIN_LED_DIN, NEO_GRB + NEO_KHZ800);" in starter
    assert "led.show();" in starter
    assert "pinMode(PIN_TOUCH_OUT, INPUT);" in starter and "digitalRead(PIN_TOUCH_OUT)" in starter


def test_an_unpowered_touch_pad_is_reported():
    wires = [wire for wire in KEY_WIRES if "touch.VCC" not in wire] + [("mcu.3V3", "oled.VCC", "imu.VCC")]
    _, report = key(wires=wires)
    assert "touch.VCC is not connected" in report.warnings


def test_a_touch_pad_fed_5_v_into_a_c3_pin_is_an_error():
    wires = [("charger.+", "mcu.5V", "led.5V", "touch.VCC")] + [
        wire for wire in KEY_WIRES[1:] if wire[0] != "mcu.3V3"] + [("mcu.3V3", "oled.VCC", "imu.VCC")]
    _, report = key(wires=wires)
    assert any("touch.OUT" in error for error in report.errors)


def test_eight_leds_draw_their_full_white_current():
    _, report = key({**KEY, "led": {"kind": "ws2812b", "count": 8}})
    bank = next(entry for entry in report.power if entry["supply"] == "charger.+")
    assert bank["draw_ma"] >= 8 * 60


def test_every_board_has_an_arduino_cli_name_and_the_guide_lists_every_kind():
    assert set(FQBN) == set(BOARDS)
    listed = re.search(r"- Kinds: (.*?)\.\n", GUIDE.read_text(encoding="utf-8"), re.S).group(1)
    named = {re.sub(r"\s*\(.*?\)", "", item).strip() for item in listed.replace("\n", " ").split(",")}
    assert named == set(KINDS)
