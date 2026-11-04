#!/usr/bin/env python3
"""Merge the LK-170 MIDI/audio defaults into existing Qt application settings."""

from datetime import datetime
from pathlib import Path
import os
import shutil
import subprocess

from PySide6.QtCore import QSettings


def configure(relative_path, values):
    root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    path = root / relative_path
    settings = QSettings(str(path), QSettings.IniFormat)
    changed = any(not settings.contains(key) or settings.value(key, type=type(value)) != value
                  for key, value in values.items())
    if not changed:
        print(f"Already configured: {path}")
        return
    if path.exists():
        backup = path.with_name(path.name + ".before-piano-" + datetime.now().strftime("%Y%m%d-%H%M%S-%f"))
        shutil.copy2(path, backup)
        print(f"Backup: {backup}")
    for key, value in values.items():
        settings.setValue(key, value)
    settings.sync()
    if settings.status() != QSettings.NoError:
        raise SystemExit(f"Cannot save {path}: {settings.status()}")
    print(f"Configured: {path}")


def main():
    # Running Qt apps would overwrite the merged file when they exit.
    for process in ("qsynth", "vmpk", "linthesia"):
        if subprocess.run(["pgrep", "-x", process], capture_output=True).returncode == 0:
            raise SystemExit(f"Close {process} before configuring MIDI.")
    soundfont = Path("/usr/share/soundfonts/FluidR3_GM.sf2")
    if not soundfont.is_file():
        raise SystemExit(f"Install soundfont-fluid first: missing {soundfont}")
    configure("vmpk.sourceforge.net/VMPK.conf", {
        "Connections/InputDriver": "ALSA",
        "Connections/OutputDriver": "ALSA",
        "Connections/InPort": "CASIO USB-MIDI",
        "Connections/OutPort": "CASIO USB-MIDI",
        "Connections/InEnabled": True,
        "Connections/OmniEnabled": True,
        "Connections/ThruEnabled": False,
        "Preferences/NumKeys": 61,
        "Preferences/StartingKey": 0,
        "Preferences/BaseOctave": 3,
    })
    configure("rncbc.org/Qsynth.conf", {
        "Settings/AudioDriver": "pulseaudio",
        "Settings/AudioDevice": "",
        "Settings/MidiDriver": "alsa_seq",
        "Settings/MidiIn": True,
        "Settings/MidiAutoConnect": False,
        "Settings/AlsaName": "Qsynth",
        "Settings/Gain": 0.3,
        "Settings/SampleRate": 48000,
        "SoundFonts/SoundFont1": str(soundfont),
        "SoundFonts/BankOffset1": "0",
        "Defaults/SoundFontDir": str(soundfont.parent),
        "Options/OutputMeters": True,
    })
    subprocess.run([
        "gsettings", "set", "com.github.linthesia.linthesia",
        "keyboard-size", "61",
    ], check=True)


if __name__ == "__main__":
    main()
