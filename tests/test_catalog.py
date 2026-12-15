"""Looking up and measuring bought parts, without the network."""

import hashlib
import json
import subprocess
import sys
import urllib.error

import cadquery as cq
import pytest

from cadsmith import catalog, parts_server
from cadsmith.cli import main
from cadsmith.web.agent import ClaudeAgent


@pytest.fixture(scope="module")
def board_step(tmp_path_factory):
    """A 60 x 40 x 2 board standing on edge (thin along Y), four 3 mm holes, a 10 mm post, filleted corners."""
    board = (cq.Workplane("XZ").box(60, 40, 2).edges("|Y").fillet(3)
             .faces("<Y").workplane().rect(50, 30, forConstruction=True).vertices().hole(3))
    post = cq.Workplane("XZ", origin=(5, -0.5, 0)).circle(5).extrude(9.5)
    path = tmp_path_factory.mktemp("step") / "board.step"
    cq.exporters.export(board.union(post), str(path))
    return path


@pytest.fixture
def service(monkeypatch, board_step):
    """A stand-in for step.parts. Returns the addresses asked for, and the record it serves."""
    data = board_step.read_bytes()
    record = {"id": "test_board", "name": "Test board", "attributes": {"model": "T1"}, "stepUrl": "https://files/b.step",
              "sha256": hashlib.sha256(data).hexdigest(), "pageUrl": "https://page/test_board"}
    asked = []

    def get(url):
        asked.append(url)
        if url.endswith(".step"):
            return data
        if "/parts?" in url:
            return json.dumps({"total": 7, "items": [record]}).encode()
        return json.dumps(record).encode()

    monkeypatch.setattr(catalog, "_get", get)
    return asked, record


def _features(measured, kind):
    return [f for f in measured["features"] if f["kind"] == kind]


def test_measures_size_holes_and_bosses_in_the_files_axes(board_step):
    measured = catalog.measure_step(board_step)
    assert measured["overall"]["size"] == pytest.approx([60, 11, 40], abs=0.01)
    (holes,) = _features(measured, "hole")
    assert (holes["axis"], holes["diameter"], holes["count"], holes["across"]) == ("Y", 3, 4, "XZ")
    assert sorted(holes["spacing"]) == [30, 50]
    assert holes["to"] - holes["from"] == pytest.approx(2)
    (boss,) = _features(measured, "boss")  # and none for the corner fillets
    assert (boss["diameter"], boss["centres"]) == (10, [(5, 0)])


def test_a_hole_split_into_two_faces_counts_once_and_a_slot_is_not_a_hole(tmp_path):
    halves = cq.Workplane("XY").box(20, 20, 4).cut(cq.Workplane("XY").circle(3).extrude(10, both=True))
    left = halves.intersect(cq.Workplane("XY").box(10, 20, 4).translate((-5, 0, 0)))
    right = halves.intersect(cq.Workplane("XY").box(10, 20, 4).translate((5, 0, 0)))
    slot = cq.Workplane("XY").box(20, 20, 4).faces(">Z").workplane().slot2D(12, 4).cutThruAll().translate((40, 0, 0))
    path = tmp_path / "split.step"
    cq.exporters.export(cq.Workplane(obj=cq.Compound.makeCompound([left.val(), right.val(), slot.val()])), str(path))
    measured = catalog.measure_step(path)
    assert [(f["diameter"], f["count"], f["centres"]) for f in measured["features"]] == [(6, 1, [(0, 0)])]
    assert measured["solids"] == 3 and len(measured["bodies"]) == 3


def test_measure_is_cached_after_one_download(service):
    asked, _ = service
    first = catalog.measure("test_board")
    count = len(asked)
    second = catalog.measure("test_board")
    assert len(asked) == count == 2
    assert second["overall"] == first["overall"] and second["verified"]
    assert catalog.describe_measurement(second) == catalog.describe_measurement(first)


def test_a_wrong_checksum_is_refused_and_not_kept(service):
    service[1]["sha256"] = "0" * 64
    with pytest.raises(ValueError, match="checksum"):
        catalog.measure("test_board")
    assert list(catalog.cache_dir().iterdir()) == []


@pytest.mark.parametrize("part_id", ["../../etc/passwd", "a/b", "", "A B", ".."])
def test_a_part_id_cannot_leave_the_cache(service, part_id):
    with pytest.raises(ValueError, match="not a part id"):
        catalog.measure(part_id)
    assert service[0] == []


def test_network_trouble_is_one_plain_error(monkeypatch, capsys):
    def fail(*_, **__):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(catalog.urllib.request, "urlopen", fail)
    assert main(["parts", "search", "sg90"]) == 2
    assert "could not reach step.parts: no route" in capsys.readouterr().err


def test_an_unreadable_step_file_is_a_plain_error(tmp_path):
    path = tmp_path / "bad.step"
    path.write_text("not a step file")
    with pytest.raises(ValueError, match="could not read"):
        catalog.measure_step(path)


def test_command_line(service, capsys):
    assert main(["parts", "search", "test", "board", "--limit", "3"]) == 0
    assert "q=test+board&pageSize=3" in service[0][0]
    assert "test_board  Test board  (model=T1)" in capsys.readouterr().out
    assert main(["parts", "measure", "test_board"]) == 0
    out = capsys.readouterr().out
    assert "4 hole d3 along Y" in out and "https://page/test_board" in out
    assert main(["parts", "measure", "test_board", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["id"] == "test_board"


def test_tool_server_answers(service):
    def call(name, **arguments):
        return parts_server.answer({"id": 1, "method": "tools/call", "params": {"name": name, "arguments": arguments}})["result"]

    assert "test_board" in call("search", query="board")["content"][0]["text"]
    assert "4 hole d3" in call("measure", id="test_board")["content"][0]["text"]
    assert call("measure", id="../x")["isError"]
    assert parts_server.answer({"method": "notifications/initialized"}) is None
    assert parts_server.answer({"id": 2, "method": "nope"})["error"]["code"] == -32601


def test_the_agent_gets_a_server_that_starts_and_ignores_the_project_folder(tmp_path):
    (tmp_path / "json.py").write_text("raise SystemExit('imported from the project')")
    arguments = ClaudeAgent(tmp_path)._arguments()
    config = json.loads(open(arguments[arguments.index("--mcp-config") + 1], encoding="utf-8").read())
    server = config["mcpServers"]["parts"]
    messages = "".join(json.dumps(m) + "\n" for m in ({"id": 1, "method": "initialize", "params": {}},
                                                      {"method": "notifications/initialized"},
                                                      {"id": 2, "method": "tools/list"}))
    done = subprocess.run([server["command"], *server["args"]], input=messages, cwd=tmp_path, capture_output=True,
                          text=True, timeout=60)
    replies = [json.loads(line) for line in done.stdout.splitlines()]
    assert server["command"] == sys.executable
    assert [tool["name"] for tool in replies[1]["result"]["tools"]] == ["search", "measure"]
