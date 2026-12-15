"""Shared shapes for the tests."""

import cadquery as cq
import pytest


def box(x, y, z, at=(0, 0, 0)):
    return cq.Workplane("XY").box(x, y, z).translate(at).val()


@pytest.fixture
def open_box():
    def make(wall, length=40, width=30, height=20):
        return cq.Workplane("XY").box(length, width, height).faces(">Z").shell(-wall).val()

    return make


@pytest.fixture(autouse=True)
def _own_parts_cache(monkeypatch, tmp_path_factory):
    """Keep the parts cache of whoever runs the tests out of them."""
    monkeypatch.setenv("CADSMITH_PARTS_CACHE", str(tmp_path_factory.mktemp("parts")))


@pytest.fixture(autouse=True)
def _no_firmware_compile(monkeypatch):
    """Builds in tests do not shell out to arduino-cli; test_compile.py turns it back on where it needs it."""
    monkeypatch.setenv("CADSMITH_FIRMWARE_CHECK", "0")
