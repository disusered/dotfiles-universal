#!/usr/bin/env python3
"""Claude Code PreToolUse guard in front of `snip hook`.

snip rewrites `cmd args > file` into `snip -- cmd args > file`, so a file or the next
command in a pipe receives snip's shortened output ("... more output") instead of the
real bytes. This guard passes such commands through untouched and hands every other
command to `snip hook` as before. It never blocks a command; on any doubt it lets the
command run without snip.
"""
import json
import subprocess
import sys

SNIP = "/home/carlos/go/bin/snip"
HARMLESS_TARGETS = ("&1", "&2", "/dev/null")


def writes_output_elsewhere(command: str) -> bool:
    """True when stdout leaves the terminal: an unquoted `|` pipe or `>` to a file."""
    quote = None
    i = 0
    n = len(command)
    while i < n:
        c = command[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 2
                continue
            if c == quote:
                quote = None
        elif c == "\\":
            i += 2
            continue
        elif c in ("'", '"'):
            quote = c
        elif c == "|":
            if command[i + 1:i + 2] == "|" or command[i - 1:i] == "|":
                i += 1
                continue
            return True
        elif c == ">":
            j = i + 1
            if command[j:j + 1] in (">", "|"):
                j += 1
            while j < n and command[j] in " \t":
                j += 1
            if not command.startswith(HARMLESS_TARGETS, j):
                return True
        i += 1
    return False


def main() -> int:
    data = sys.stdin.buffer.read()
    try:
        payload = json.loads(data)
        command = payload.get("tool_input", {}).get("command", "")
    except (ValueError, AttributeError):
        return 0
    if isinstance(command, str) and writes_output_elsewhere(command):
        return 0
    subprocess.run([SNIP, "hook"], input=data, stdout=sys.stdout.buffer, check=False)
    return 0


if __name__ == "__main__":
    sys.exit(main())
