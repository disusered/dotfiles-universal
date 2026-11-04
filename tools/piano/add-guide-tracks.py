#!/usr/bin/env python3
"""Extract up to two MIDI practice tracks and add LK-170 navigation guides.

Track numbers are zero-based SMF track indexes, not MIDI channel numbers.
Selected tracks become practice channels 1/2; note-only copies use 3/4.
Other tracks retain metadata/SysEx but omit channel events, explicitly reported.
In Linthesia, set practice tracks to Learning and guides to Played Automatically.
Use Casio Navi. Ch 04 (guides 3/4). Physical lighting requires a hardware test.
"""

import argparse
from collections import Counter
from dataclasses import dataclass
import json
from pathlib import Path
import struct


class MidiError(ValueError):
    pass


@dataclass(frozen=True)
class Event:
    tick: int
    status: int
    data: bytes
    meta_type: int | None = None

    @property
    def note(self):
        return self.status < 0xF0 and self.status & 0xF0 in (0x80, 0x90)

    @property
    def note_on(self):
        return self.note and self.status & 0xF0 == 0x90 and self.data[1] != 0


def vlq(value):
    if not 0 <= value <= 0x0FFFFFFF:
        raise MidiError(f"Delta/length outside SMF VLQ range: {value}")
    result = [value & 0x7F]
    while value > 0x7F:
        value >>= 7
        result.insert(0, 0x80 | (value & 0x7F))
    return bytes(result)


def read_vlq(data, offset):
    value = 0
    for _ in range(4):
        if offset >= len(data):
            raise MidiError("Truncated variable-length quantity")
        byte = data[offset]
        offset += 1
        value = (value << 7) | (byte & 0x7F)
        if byte < 0x80:
            return value, offset
    raise MidiError("SMF variable-length quantity exceeds four bytes")


def parse_track(data):
    events, offset, tick, running = [], 0, 0, None
    while offset < len(data):
        delta, offset = read_vlq(data, offset)
        tick += delta
        if offset >= len(data):
            raise MidiError("Missing event after delta time")
        status = data[offset]
        if status < 0x80:
            if running is None:
                raise MidiError("Data byte without running status")
            status = running
        else:
            offset += 1
        if 0x80 <= status < 0xF0:
            running = status
            length = 1 if status & 0xF0 in (0xC0, 0xD0) else 2
            payload = data[offset:offset + length]
            if len(payload) != length or any(byte >= 0x80 for byte in payload):
                raise MidiError("Invalid or truncated channel event")
            offset += length
            events.append(Event(tick, status, payload))
        elif status in (0xF0, 0xF7, 0xFF):
            running = None
            meta_type = None
            if status == 0xFF:
                if offset >= len(data):
                    raise MidiError("Missing meta-event type")
                meta_type = data[offset]
                offset += 1
            length, offset = read_vlq(data, offset)
            payload = data[offset:offset + length]
            if len(payload) != length:
                raise MidiError("Truncated meta/SysEx event")
            offset += length
            events.append(Event(tick, status, payload, meta_type))
            if meta_type == 0x2F:
                if payload or offset != len(data):
                    raise MidiError("Invalid End-of-Track or data after it")
                return events
        else:
            raise MidiError(f"Unsupported SMF status 0x{status:02x}")
    raise MidiError("Track lacks End-of-Track")


def read_midi(path):
    data = path.read_bytes()
    if len(data) < 14 or data[:4] != b"MThd":
        raise MidiError("Not a Standard MIDI File")
    header_length = struct.unpack_from(">I", data, 4)[0]
    if header_length < 6 or 8 + header_length > len(data):
        raise MidiError("Invalid MIDI header length")
    format_, count, division = struct.unpack_from(">HHH", data, 8)
    if format_ not in (0, 1) or not count or (format_ == 0 and count != 1):
        raise MidiError("Only well-formed type 0/1 MIDI files are supported")
    if division == 0:
        raise MidiError("MIDI time division must be nonzero")
    tracks, offset = [], 8 + header_length
    for _ in range(count):
        if data[offset:offset + 4] != b"MTrk" or offset + 8 > len(data):
            raise MidiError("Missing/truncated MIDI track header")
        size = struct.unpack_from(">I", data, offset + 4)[0]
        offset += 8
        if offset + size > len(data):
            raise MidiError("Track length exceeds file")
        tracks.append(parse_track(data[offset:offset + size]))
        offset += size
    if offset != len(data):
        raise MidiError("Unexpected bytes after the declared tracks")
    return division, tracks


def encode_track(events):
    data, previous = bytearray(), 0
    for event in events:
        data.extend(vlq(event.tick - previous))
        previous = event.tick
        data.append(event.status)
        if event.status == 0xFF:
            data.append(event.meta_type)
        if event.status >= 0xF0:
            data.extend(vlq(len(event.data)))
        data.extend(event.data)
    return b"MTrk" + struct.pack(">I", len(data)) + data


def describe(index, events):
    notes = [e for e in events if e.note_on and e.status & 15 != 9]
    names = [e.data.decode("utf-8", errors="replace") for e in events if e.meta_type == 3]
    return {
        "track": index, "name": names[0] if names else "(unnamed)",
        "melodic_notes": len(notes),
        "channels": sorted({(e.status & 15) + 1 for e in notes}),
        "range": [min(e.data[0] for e in notes), max(e.data[0] for e in notes)] if notes else None,
        "drum_notes": sum(e.note_on and e.status & 15 == 9 for e in events),
    }


def validate_notes(events, track_index):
    active = Counter()
    for event in events:
        if not event.note:
            continue
        note = event.data[0]
        if not 36 <= note <= 96:
            raise MidiError(f"Track {track_index}: MIDI note {note} is outside LK-170 range 36–96")
        if event.note_on:
            active[note] += 1
        elif active[note]:
            active[note] -= 1
        else:
            raise MidiError(f"Track {track_index}: unmatched NoteOff for {note} at tick {event.tick}")
    if any(active.values()):
        raise MidiError(f"Track {track_index}: notes remain on at end: {dict(+active)}")


def convert(tracks, selected, octave_shift):
    output, guides, report = [], [], []
    for index, events in enumerate(tracks):
        if index not in selected:
            omitted = sum(e.status < 0xF0 for e in events)
            output.append([e for e in events if e.status >= 0xF0])
            if omitted:
                report.append(f"Track {index}: omitted {omitted} unselected channel events; metadata/SysEx retained")
            continue
        slot = selected.index(index)
        info = describe(index, events)
        if len(info["channels"]) != 1:
            raise MidiError(f"Track {index}: expected one melodic note channel, found {info['channels']}; split voices explicitly before conversion")
        source_channel = info["channels"][0] - 1
        label = f"Practice {slot + 1} - Learning - channel {slot + 1} - {info['name']}"
        practice = [Event(0, 0xFF, label.encode("utf-8"), 3)]
        guide = [Event(0, 0xFF, f"Guide {slot + 1} - Automatic - channel {slot + 3}".encode(), 3)]
        omitted = 0
        for event in events:
            if event.status >= 0xF0:
                if event.meta_type != 3:
                    practice.append(event)
                continue
            if event.status & 15 != source_channel:
                omitted += 1
                continue
            payload = event.data
            if event.note:
                pitch = payload[0] + 12 * octave_shift
                if not 36 <= pitch <= 96:
                    raise MidiError(f"Track {index}: shifted MIDI note {pitch} outside LK-170 range 36–96; choose an explicit --octave-shift or another arrangement")
                payload = bytes((pitch, payload[1]))
                guide.append(Event(event.tick, (event.status & 0xF0) | (slot + 2), payload))
            practice.append(Event(event.tick, (event.status & 0xF0) | slot, payload))
        validate_notes(practice, index)
        guide.append(Event(events[-1].tick, 0xFF, b"", 0x2F))
        output.append(practice)
        guides.append(guide)
        report.append(f"Track {index}: {info['melodic_notes']} notes → practice channel {slot + 1}, guide channel {slot + 3}; omitted {omitted} events from other channels")
    output.extend(guides)
    if len(output) > 65535:
        raise MidiError("Output exceeds MIDI track-count limit")
    return output, report


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", nargs="?", type=Path, help="new file; existing files are never overwritten")
    parser.add_argument("--tracks", help="one or two zero-based track indexes, e.g. 1,2")
    parser.add_argument("--octave-shift", type=int, default=0, help="explicit global octave shift of selected notes")
    parser.add_argument("--list", action="store_true", help="report tracks without writing anything")
    args = parser.parse_args()
    try:
        division, tracks = read_midi(args.input)
        descriptions = [describe(i, track) for i, track in enumerate(tracks)]
        print(json.dumps(descriptions, indent=2))
        if args.list:
            return
        if args.output is None:
            raise MidiError("Provide an output path or use --list")
        if args.input.resolve() == args.output.resolve():
            raise MidiError("Output must differ from original input")
        selected = ([int(x) for x in args.tracks.split(",")] if args.tracks is not None
                    else [d["track"] for d in descriptions if d["melodic_notes"]])
        if not 1 <= len(selected) <= 2 or len(set(selected)) != len(selected):
            raise MidiError(f"Select one or two distinct tracks with --tracks; selection is {selected}. No hand split is inferred.")
        if any(index < 0 or index >= len(tracks) for index in selected):
            raise MidiError("Selected track index does not exist")
        result, report = convert(tracks, selected, args.octave_shift)
        encoded = b"MThd" + struct.pack(">IHHH", 6, 1, len(result), division)
        encoded += b"".join(encode_track(track) for track in result)
        with args.output.open("xb") as file:
            file.write(encoded)
        print("\n".join(report))
        print(f"Wrote {args.output}; original unchanged. Shift: {args.octave_shift} octaves.")
    except (MidiError, OSError, ValueError) as error:
        parser.exit(1, f"Error: {error}\n")


if __name__ == "__main__":
    main()
