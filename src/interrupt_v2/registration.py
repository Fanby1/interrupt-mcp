"""Reversible Linux MCP registration edit for an offline, exclusively held route."""
import json
import os
from pathlib import Path
import re
import tempfile
import tomllib

from .runner import save


def read(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("expected private regular config file")
    return path.read_bytes().decode("utf8")


def registration(text):
    return tomllib.loads(text)["mcp_servers"]["interrupt"]


def plan(home, legacy, python):
    path = Path(legacy["path"])
    text = read(path)
    expected = dict(command=legacy["command"], args=[legacy["script"]["path"], "serve"])
    if registration(text) != expected:
        raise ValueError("registration changed")
    # Restrict the saved span to two string assignments. No inline comments,
    # other tables, credentials or arbitrary multi-line TOML in the journal.
    string = r'"(?:[^"\\\r\n]|\\.)*"'
    pattern = (rf'(?<![\w.-])(?:command|"command")[ \t]*=[ \t]*{string}'
               rf'(?P<sep>[ \t]*(?:,|\r?\n)[ \t]*)'
               rf'(?:args|"args")[ \t]*=[ \t]*\[[ \t]*{string}[ \t]*,[ \t]*{string}[ \t]*\]')
    matches = [m for m in re.finditer(pattern, text) if fragment(m[0]) == expected]
    if len(matches) != 1:
        raise ValueError("unsupported registration layout")
    old = matches[0][0]
    args = ["-I", "-m", "interrupt_v2.cli", "--home", str(home), "mcp", "--mode", "full"]
    new = ("command = " + json.dumps(str(python), ensure_ascii=False) + matches[0]["sep"]
           + "args = " + json.dumps(args, ensure_ascii=False))
    replace(text, old, new)
    return dict(path=str(path), old=old, new=new)


def stage(home, legacy, python):
    journal = home / "registration.json"
    if journal.exists() or journal.is_symlink():
        raise ValueError("existing registration journal")
    save(journal, plan(home, legacy, python))


def apply(home, *, rollback=False):
    record = json.loads(read(home / "registration.json"))
    return edit(record, rollback=rollback)


def edit(record, *, rollback=False):
    path = Path(record["path"])
    before, after = (record[key] for key in (("new", "old") if rollback else ("old", "new")))
    text = read(path)
    updated = replace(text, before, after)
    if updated == text:
        return False
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        tmp = Path(stream.name)
        try:
            stream.write(updated.encode("utf8"))
            stream.flush()
            os.fsync(stream.fileno())
            if read(path) != text:
                raise ValueError("concurrent config edit")
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)
    fd = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
    return True


def fragment(span):
    if "\n" in span:
        return tomllib.loads(span)
    return tomllib.loads("entry = {" + span + "}")["entry"]


def replace(text, before, after):
    if text.count(after) == 1 and registration(text) == fragment(after):
        return text
    if text.count(before) != 1 or registration(text) != fragment(before):
        raise ValueError("registration changed")
    updated = text.replace(before, after, 1)
    expected = tomllib.loads(text)
    expected["mcp_servers"]["interrupt"] = fragment(after)
    if tomllib.loads(updated) != expected:
        raise ValueError("ambiguous registration")
    return updated
