"""Talk to the local Claude Code command line, which edits the workspace model."""

from __future__ import annotations

import ast
import json
import os
import shutil
import subprocess
import sys
import threading
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Callable

from cadsmith import catalog

AGENT_TIMEOUT = 2700  # a large assembly can take the agent well over 15 minutes
SYSTEM_PROMPT = """You write and edit a parametric 3D-printable CadQuery model in ./model.py. It is the only file you
change, except ./firmware/main.cpp when the user asks what the electronics should do. A new project has no model.py
yet: create it.

The file must define parts() returning {name: cq.Workplane}, every part in its assembled position, in millimetres.
All dimensions go in a Params class at the top. Optional module-level settings:
- FITS = [Fit("a", "b", min_clearance=0.3, seat="z")], from `from cadsmith import Fit`. seat names the axis along which
  two parts may rest on each other.
- ORIENT = {"name": "-Z"}, the face that goes on the print bed.
- QUANTITY = {"name": 2}, copies to print.
- BOUGHT = {"name"}, parts that are bought, not printed.
- LABELS = {"name": "ESP32-C3 SuperMini"}, what a part is, shown with an arrow in the viewer. Label each module
  the user buys (board, servo, sensor, screen, battery) with its real name, and the main printed parts with a short
  role such as "Servo bracket". Leave screws, nuts and horns out; of several identical parts, label one.
Helpers are in cadsmith.cadlib; their signatures are listed below.

After every turn the model is built and measured for you: walls under 0.8 mm fail, and every pair of parts needs 0.3 mm
of clearance unless a Fit says otherwise. You cannot run commands. You will then be shown what you built and asked to
fix or confirm it. Make the edit, then say what changed in one or two short sentences, in the language the user writes
in. Do not mention builds or checks still to come.

A message may end with notes the user pinned on the model. Each names a part, a point on its surface in model
millimetres and the way that face points. Make the change the note asks for at that spot: find the feature in
model.py from the part and the coordinates, change it, and leave the rest of the model alone.

A message may also list files the user attached, under uploads/. Read a picture to see it: it may be a screenshot
of this model with a problem marked, a sketch, or a photo of a real part to match. An STL is a ready-made mesh,
such as a sculpted figure: load it with import_stl from cadsmith.cadlib.meshes, size it to what the user asks,
and build the printed parts around it (a base, a peg, a mount). Never Read an STL. A mesh can only be moved,
scaled, unioned and cut, so keep its own shape and do the design work in the parts you build."""
#: Added to the prompt when the studio lets the agent run git (CADSMITH_AGENT_GIT).
GIT_PROMPT = """

# Git

Git is the one command you can run, through Bash, and it is signed in to GitHub for the user. Use it only when the
user asks you to push or publish.

This project folder sits inside the studio's projects repository, which the studio commits and pushes by itself after
every turn. Never commit, push, pull, reset or add a remote there: a plain `git push` from here would send every
project and every chat to the remote.

To publish this project to a repository of its own, keep a separate git directory in ./.publish:

    git --git-dir=.publish --work-tree=. init -q -b main        (only when .publish does not exist yet)
    git --git-dir=.publish --work-tree=. add -f README.md model.py firmware builds/v7/preview.png
    git --git-dir=.publish --work-tree=. commit -q -m "what changed"
    git --git-dir=.publish --work-tree=. push https://github.com/owner/repo.git main

Add only what the user wants published. Leave out events.jsonl, session.json and uploads/ unless they ask: the chat
can hold private things, such as a token. If git does not know who is committing, put
`-c user.name=cadsmith -c user.email=cadsmith@localhost` right after `git`. When a push is refused, give the user
git's own message; do not retry with --force unless they ask."""
#: Added when the studio lets the agent compile and flash the firmware (CADSMITH_AGENT_FLASH).
FLASH_COMMANDS = ("arduino-cli", "pio", "platformio")
FLASH_PROMPT = """

# Flashing the board

You can run arduino-cli, pio and platformio through Bash, to compile the firmware and flash the board the user has
plugged in. Do it only when the user asks. Use whichever of them is installed.

- The files of the build's PlatformIO project (platformio.ini, include/pins.h, src/main.cpp) are listed with their
  text under "firmware" in the latest builds/v*/report.json. Write the project you compile under ./firmware/, and
  keep ./firmware/main.cpp as the one sketch you edit: copy it into the project, never the other way round.
- Find the port first (`arduino-cli board list` or `pio device list`). With no board there, stop and say so.
- Before any upload, match the chip that list reports against the board wired in model.py (an ESP32-C3 is not an
  ESP32). On a mismatch, do not upload: say which board is plugged in and which one the wiring names.
- Compile before you upload. Fix what the compiler reports in main.cpp, and do not upload a sketch that failed.
- Installing a core or a library downloads a lot: give that command a long timeout.
- Have the sketch print to Serial at 115200 at boot and whenever its state changes, such as "screen ok",
  "imu missing" or "mood -> HAPPY". Those lines are how a fault gets found.
- `arduino-cli monitor` never stops by itself. To read the board, run it with a Bash timeout of about 10 seconds
  and read what it printed. If that gives you nothing, ask the user to open a serial monitor and paste the lines.
- You cannot see the board. After an upload, tell the user what they should see on it, and ask what they do see."""
GUIDE_FILE = Path(__file__).parent / "design_guide.md"
CADLIB_DIR = Path(__file__).parent.parent / "cadlib"


def cadlib_reference() -> str:
    """Every public cadlib function as a signature and a one-line summary, read without importing CadQuery."""
    lines = []
    for path in sorted(CADLIB_DIR.glob("*.py")):
        if path.name == "__init__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef) and not node.name.startswith("_")]
        tables = [target.id for node in tree.body if isinstance(node, (ast.Assign, ast.AnnAssign))
                  for target in (node.targets if isinstance(node, ast.Assign) else [node.target])
                  if isinstance(target, ast.Name) and target.id.isupper() and not target.id.startswith("_")]
        if not functions and not tables:
            continue
        lines.append(f"cadsmith.cadlib.{path.stem}")
        if tables:
            lines.append("  tables: " + ", ".join(tables))
        for node in functions:
            summary = (ast.get_docstring(node) or "").split("\n")[0]
            lines.append(f"  {node.name}({ast.unparse(node.args)})" + (f": {summary}" if summary else ""))
    return "\n".join(lines)


@lru_cache(maxsize=1)
def system_prompt() -> str:
    """The contract, the design guide and the helper list, as one prompt."""
    return f"{SYSTEM_PROMPT}\n\n{GUIDE_FILE.read_text(encoding='utf-8')}\n# Helpers\n\n{cadlib_reference()}"


@dataclass
class AgentResult:
    ok: bool
    error: str | None = None


#: What the contract says about commands and files, swapped when the studio grants the agent commands.
NO_COMMANDS = "You cannot run commands."
SOME_COMMANDS = ("You can run only the commands named under Git or Flashing the board below, through Bash, and only "
                 "when the user asks.")
ONE_SKETCH = "except ./firmware/main.cpp when the user asks what the electronics should do."
FIRMWARE_FOLDER = ("except the files under ./firmware/: main.cpp when the user asks what the electronics should do, "
                   "and the project you compile when you flash the board.")


def contract(git: bool = False, flash: bool = False) -> str:
    """The system prompt for this studio: the commands it allows are stated, never contradicted."""
    prompt = system_prompt()
    if git or flash:
        prompt = prompt.replace(NO_COMMANDS, SOME_COMMANDS)
    if flash:
        prompt = prompt.replace(ONE_SKETCH, FIRMWARE_FOLDER)
    return prompt + (GIT_PROMPT if git else "") + (FLASH_PROMPT if flash else "")


#: The parts lookup is a tool of its own, so it works without giving the agent a shell.
PARTS_TOOLS = ("mcp__parts__search", "mcp__parts__measure")


def _parts_config() -> Path:
    """The file that tells Claude Code how to start the parts lookup. A file, because Windows mangles JSON arguments."""
    # -I: the server starts in the project folder, and must not import a module from there.
    server = {"command": sys.executable, "args": ["-I", "-c", "from cadsmith.parts_server import main; main()"]}
    override = os.environ.get("CADSMITH_PARTS_CACHE")
    if override:
        server["env"] = {"CADSMITH_PARTS_CACHE": override}
    path = catalog.cache_dir() / "mcp.json"
    text = json.dumps({"mcpServers": {"parts": server}}).encode()
    if not path.exists() or path.read_bytes() != text:
        catalog.write_file(path, text)
    return path


def _target(tool_input: dict) -> str:
    for key in ("file_path", "path", "pattern", "command", "query", "id"):
        if key in tool_input:
            return str(tool_input[key])
    return ""


class ClaudeAgent:
    """One continuing conversation with Claude Code, restricted to reading and editing files."""

    def __init__(self, workspace: Path, command: list[str] | None = None, session_id: str | None = None,
                 git: bool = False, env: dict[str, str] | None = None, flash: bool = False):
        self.workspace = workspace
        self.git = git  # may also run git, with ``env`` signing it in
        self.env = env
        self.flash = flash  # may also compile and flash the firmware
        self.command = command or ["claude"]
        self.session_id = session_id
        self._process: subprocess.Popen | None = None
        self._lock = threading.Lock()
        self.stopped = False

    def _arguments(self) -> list[str]:
        commands = (("git",) if self.git else ()) + (FLASH_COMMANDS if self.flash else ())
        arguments = [*self.command, "-p", "--output-format", "stream-json", "--verbose",
                     "--permission-mode", "acceptEdits",
                     "--allowedTools", ",".join(["Read", "Edit", "Write", *PARTS_TOOLS, *(f"Bash({name}:*)" for name in commands)]),
                     "--disallowedTools", ("" if commands else "Bash,") + "WebFetch,WebSearch,Agent",
                     "--setting-sources", "project", "--strict-mcp-config", "--mcp-config", str(_parts_config()),
                     "--append-system-prompt",
                     contract(git=self.git, flash=self.flash)]
        if self.session_id:
            arguments += ["--resume", self.session_id]
        return arguments

    def _handle(self, line: str, emit: Callable[[str, str], None]) -> str | None:
        """Turn one output line into events. Returns an error message from a failed result."""
        try:
            message = json.loads(line)
        except ValueError:
            return None
        kind = message.get("type")
        if message.get("session_id"):
            self.session_id = message["session_id"]
        if kind == "assistant":
            for block in message.get("message", {}).get("content", []):
                if block.get("type") == "text" and block.get("text", "").strip():
                    emit("text", block["text"].strip())
                elif block.get("type") == "tool_use":
                    target = _target(block.get("input") or {}).replace(f"{self.workspace}/", "")
                    emit("tool", f"{block.get('name', 'Tool')} {target}".strip())
        elif kind == "result" and message.get("is_error"):
            return str(message.get("result") or message.get("subtype") or "the agent reported an error")
        return None

    def run(self, prompt: str, emit: Callable[[str, str], None]) -> AgentResult:
        self.stopped = False
        try:
            arguments = self._arguments()
            # On Windows an npm install is claude.cmd, which Popen finds only by its full path.
            arguments[0] = shutil.which(arguments[0]) or arguments[0]
            process = subprocess.Popen(arguments, cwd=self.workspace, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                       stderr=subprocess.PIPE, text=True, encoding="utf-8", errors="replace",
                                       bufsize=1, env=self.env)
        except FileNotFoundError:
            return AgentResult(False, f"could not find the {self.command[0]!r} command; install and sign in to Claude Code")
        with self._lock:
            self._process = process
        timed_out = threading.Event()
        timer = threading.Timer(AGENT_TIMEOUT, lambda: (timed_out.set(), process.kill()))
        timer.start()
        failure = None
        try:
            process.stdin.write(prompt)
            process.stdin.close()
            for line in process.stdout:
                failure = self._handle(line, emit) or failure
            process.wait()
            stderr = process.stderr.read()
        finally:
            timer.cancel()
            with self._lock:
                self._process = None
        if self.stopped:
            return AgentResult(False, "stopped")
        if timed_out.is_set():
            return AgentResult(False, f"the agent ran out of time after {AGENT_TIMEOUT // 60} minutes")
        if failure or process.returncode:
            return AgentResult(False, failure or stderr[-600:].strip() or f"the agent exited with {process.returncode}")
        return AgentResult(True)

    def stop(self) -> bool:
        with self._lock:
            if self._process is None:
                return False
            self.stopped = True
            self._process.kill()
            return True
