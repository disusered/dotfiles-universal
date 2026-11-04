#!/usr/bin/env python3
"""Write a C-D-E-F exercise with a separate channel-4 lighting guide.

In Linthesia, set Practice to Learning and Guide to Played Automatically.
On the LK-170 select Navi. Ch 04, enable Keylight, and mute the right
navigation part if you want guidance without automatic note sound.
Physical key lighting depends on the keyboard and must be checked live.
"""

import argparse
from pathlib import Path
import struct


def variable_length(value):
    data = [value & 0x7F]
    while value > 0x7F:
        value >>= 7
        data.insert(0, (value & 0x7F) | 0x80)
    return bytes(data)


def track(name, channel):
    label = name.encode("ascii")
    data = b"\x00\xff\x03" + variable_length(len(label)) + label
    data += b"\x00\xff\x51\x03\x0f\x42\x40"  # 60 BPM
    data += bytes((0, 0xC0 | channel, 0))  # acoustic grand piano
    for note in (60, 62, 64, 65):
        data += variable_length(480) + bytes((0x90 | channel, note, 80))
        data += variable_length(480) + bytes((0x80 | channel, note, 0))
    data += b"\x00\xff\x2f\x00"
    return b"MTrk" + struct.pack(">I", len(data)) + data


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "output", nargs="?", type=Path,
        default=Path.home() / "Music" / "Piano" / "Casio-CDEF-guide.mid",
    )
    args = parser.parse_args()
    data = b"MThd" + struct.pack(">IHHH", 6, 1, 2, 480)
    data += track("Practice - Learning - channel 1", 0)
    data += track("Guide - Automatic - channel 4", 3)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(data)
    print(args.output)


if __name__ == "__main__":
    main()
