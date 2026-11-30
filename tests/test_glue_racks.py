"""Holders inside a case are separate racks glued in, and the Fit the guide prescribes passes the checks."""

import cadquery as cq

from cadsmith import Fit, Model, Part
from cadsmith.fit import check_fits
from cadsmith.web.agent import system_prompt

from conftest import box

WALL = 2.0


def case():
    """A 50 x 50 x 20 mm open-top case with 2 mm walls: inner floor at z=2, inner side walls at x, y = +-23."""
    return cq.Workplane("XY").box(50, 50, 20, centered=(True, True, False)).faces(">Z").shell(-WALL).val()


def glued(rack, *fits):
    return check_fits(Model("m", [Part("case", case()), Part("rack_mcu", rack)], list(fits)))[0]


def test_the_agent_is_told_to_glue_in_racks_instead_of_casting_pads():
    prompt = system_prompt()
    assert "## Racks inside a case" in prompt
    assert "never a pad cast into the wall" in prompt
    assert 'Fit("case", "rack_mcu", seat="z")' in prompt
    assert "each in a pocket or on standoffs" not in prompt


def test_rack_glued_to_the_floor_passes_when_seated_on_z():
    rack = box(10, 10, 6, at=(0, 0, WALL + 3))  # box() is centred: this foot sits on the floor
    assert not glued(rack).passed
    assert glued(rack, Fit("case", "rack_mcu", seat="z")).passed


def test_rack_glued_to_a_side_wall_passes_when_seated_on_x():
    inner_wall = 25 - WALL
    rack = box(8, 10, 6, at=(inner_wall - 4, 0, WALL + 8))  # back face on the wall, 3 mm above the floor
    assert not glued(rack).passed
    assert glued(rack, Fit("case", "rack_mcu", seat="x")).passed


def test_seat_on_the_glue_face_still_checks_the_other_sides():
    # Glued to the floor, but pressed against a side wall too: that side has no clearance.
    inner_wall = 25 - WALL
    rack = box(8, 10, 6, at=(inner_wall - 4, 0, WALL + 3))
    assert not glued(rack, Fit("case", "rack_mcu", seat="z")).passed
