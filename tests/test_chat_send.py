"""The chat box sends each message once, even with a Vietnamese IME or a quick second Enter.

Runs the page's own keydown handler under node with the DOM and network stubbed out.
"""

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

PAGE = Path(__file__).resolve().parents[1] / "src" / "cadsmith" / "web" / "static" / "index.html"

pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="needs node to run the page script")

HARNESS = r"""
const box = {value: "", placeholder: "", onkeydown: null};
const $ = id => box;
let notes = [], attachments = [{name: "shot.png"}], uploading = false;
const BASE = "/p/x";
const notesMessage = t => t;
const attachMessage = t => attachments.length ? t + " +" + attachments.length + " files" : t;
const clearNotes = () => {}, setNoting = () => {}, renderAttachments = () => {}, addEvent = () => {};
const sent = [];
let release;
const post = (path, body) => { sent.push(body.message); return new Promise(r => { release = () => r({ok: true, data: {}}); }); };
const key = extra => ({key: "Enter", shiftKey: false, isComposing: false, keyCode: 13, preventDefault() {}, ...extra});
__HANDLER__
(async () => {
  const out = {};
  box.value = "kiểu này thì ko dc";
  box.onkeydown(key({isComposing: true}));
  box.onkeydown(key({keyCode: 229}));
  out.whileComposing = sent.length;
  if (sent.length) { console.log(JSON.stringify(out)); return; }
  const first = box.onkeydown(key());
  box.value = "đèn";  // the IME commits its last word into the emptied box
  await box.onkeydown(key());
  out.whileInFlight = sent.slice();
  release(); await first;
  box.value = "GND";
  const second = box.onkeydown(key());
  release(); await second;
  out.after = sent.slice();
  out.attachmentsLeft = attachments.length;
  console.log(JSON.stringify(out));
})();
"""


def run_handler() -> dict:
    page = PAGE.read_text(encoding="utf-8")
    composing = re.search(r"^const composing=.*$", page, re.M)
    handler = re.search(r"^let sending=.*\n\$\(\"text\"\)\.onkeydown=.*$", page, re.M)
    assert composing and handler, "the chat send handler moved; update this test"
    script = HARNESS.replace("__HANDLER__", composing.group(0) + "\n" + handler.group(0))
    done = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=30)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def test_enter_that_commits_an_ime_word_does_not_send():
    assert run_handler()["whileComposing"] == 0


def test_second_enter_while_sending_does_not_resend_the_files():
    result = run_handler()
    assert result["whileInFlight"] == ["kiểu này thì ko dc +1 files"]
    assert result["after"] == ["kiểu này thì ko dc +1 files", "GND"]
    assert result["attachmentsLeft"] == 0


def test_note_editor_ignores_an_ime_enter():
    page = PAGE.read_text(encoding="utf-8")
    assert 'input.onkeydown=k=>{if(k.key==="Enter"&&!k.shiftKey&&!composing(k))' in page
