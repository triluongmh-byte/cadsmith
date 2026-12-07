"""Builds that fail for reasons outside model.py: the studio heals what it can and tells the agent the rest."""

import subprocess
import sys

from cadsmith.web import server as server_module
from cadsmith.web.pipeline import PROGRESS_FILE, build_version
from cadsmith.web.server import Projects, slow_steps
from tests.test_web import GOOD, fake_agent, kinds, wait_idle

ANSWERS = 'say(type="assistant", message={"content": [{"type": "text", "text": "Done."}]})\nsay(type="result", is_error=False)\n'


def studio_with(tmp_path, script=ANSWERS):
    studio = Projects(tmp_path / "root", agent_command=fake_agent(tmp_path, script)).create("project")
    studio.model.write_text(GOOD)
    return studio


def test_the_pipeline_notes_each_step_as_it_starts(tmp_path):
    (tmp_path / "model.py").write_text(GOOD)
    build_version(tmp_path, 1, "x1c")
    steps = [line.split("\t")[1] for line in (tmp_path / "builds" / "v1" / PROGRESS_FILE).read_text().splitlines()]
    assert steps[:3] == ["running model.py", "exporting block", "checking how block prints"]
    assert steps[-1] == "done"


def test_slow_steps_are_listed_slowest_first(tmp_path):
    progress = tmp_path / PROGRESS_FILE
    progress.write_text("0.0\trunning model.py\n290.0\texporting spring\n290.5\tchecking how spring prints\n")
    assert slow_steps(progress, 450).splitlines() == [
        "- running model.py: 290 s", "- checking how spring prints: 160 s (still running when the build was stopped)"]
    assert slow_steps(tmp_path / "missing.txt", 450) == ""


def test_a_build_out_of_time_tells_the_agent_where_the_time_went(tmp_path, monkeypatch):
    studio = studio_with(tmp_path)

    def too_slow(command, **kwargs):
        out = studio.builds / f"v{command[4]}"
        out.mkdir(parents=True)
        (out / PROGRESS_FILE).write_text("0.0\trunning model.py\n12.0\tchecking how spring prints\n")
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(server_module.subprocess, "run", too_slow)
    error = studio.build()["error"]
    assert "helix or sweep" in error
    assert f"checking how spring prints: {server_module.BUILD_TIMEOUT - 12} s (still running" in error


def test_a_broken_studio_python_is_reinstalled_and_the_build_tried_again(tmp_path, monkeypatch):
    studio = studio_with(tmp_path)
    real = sys.executable
    monkeypatch.setattr(server_module.sys, "executable", str(tmp_path / "deleted" / "python3"))
    repairs = []

    def repair():
        repairs.append(1)
        monkeypatch.setattr(server_module.sys, "executable", real)

    monkeypatch.setattr(server_module, "repair_python", repair)
    report = studio.build()
    assert repairs == [1] and report["ok"] and report["version"] == 1
    assert "Reinstalling it with uv sync" in studio.events[-1]["text"]


def test_a_studio_that_stays_broken_is_not_handed_to_the_agent_to_fix(tmp_path, monkeypatch):
    writes = f'pathlib.Path("model.py").write_text({GOOD!r} + "# " + str(time.time()))\n' + ANSWERS
    studio = studio_with(tmp_path, writes)
    monkeypatch.setattr(server_module.sys, "executable", str(tmp_path / "deleted" / "python3"))
    monkeypatch.setattr(server_module, "repair_python", lambda: "uv is not installed")
    studio.send("a block")
    wait_idle(studio)
    assert kinds(studio) == ["user", "text", "build", "note", "error"]  # one agent run, no repair prompt
    assert "studio itself is broken" in studio.events[-1]["text"] and "uv is not installed" in studio.events[-1]["text"]


def test_a_message_rebuilds_a_model_whose_last_build_failed(tmp_path):
    studio = studio_with(tmp_path)
    studio.error = "the studio's Python could not start"
    studio.send("it is fixed now, build again")
    wait_idle(studio)
    assert "build" in kinds(studio) and studio.error is None and studio.report["version"] == 1


def test_a_question_after_a_good_build_still_does_not_build(tmp_path):
    studio = studio_with(tmp_path)
    studio.build()
    studio.send("how tall is it?")
    wait_idle(studio)
    assert kinds(studio) == ["user", "text"]


def test_a_message_rebuilds_a_model_changed_since_its_last_good_build(tmp_path):
    studio = studio_with(tmp_path)
    studio.build()
    studio.model.write_text(GOOD + "# changed, but its build broke before a restart\n")
    studio.send("build it again")
    wait_idle(studio)
    assert studio.report["version"] == 2
