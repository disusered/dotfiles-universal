# Ardour MIDI Recording Runbook (Casio USB-MIDI)

1. **Launch Ardour**: Open `ardour9`.
2. **Audio/MIDI Setup**: Choose backend **JACK/PipeWire** (sample rate 48 kHz).
3. **Add MIDI Track**: `Track` → `Add Track, Bus or VCA...` → Template: **MIDI Tracks**, Instrument: **ACE Reasonable Synth** (or **a-Fluid Synth** loading `/usr/share/soundfonts/FluidR3_GM.sf2`).
4. **Connect Input**: Open `Window` → `MIDI Connection Manager` (or `Alt+M`). Under **Hardware**, locate `CASIO USB-MIDI` (bridged from ALSA to JACK via `pipewire-jack`). Connect it to the track's MIDI in.
   - *Troubleshooting*: If `CASIO USB-MIDI` is missing, verify `aconnect -l` lists client 24 and run `pw-link -l` to check PipeWire's active MIDI bridge nodes.
5. **Record Take**:
   - Arm the track (click the track's red record button).
   - Arm transport (click main record in the transport toolbar, or press `Shift+Space`).
   - Press `Space` to roll; play notes on the Casio keyboard.
   - Press `Space` to stop.
6. **Playback**: Disarm the record button, return transport to start (`Home`), and press `Space` to play back the take through your default PipeWire audio output.

## Generic MIDI Control Surface (Optional)
Enable via `Edit` → `Preferences` → `Control Surfaces` → check **Generic MIDI**. Double-click it to set incoming port to `CASIO USB-MIDI`. `Ctrl + Middle-Click` on any fader or synth knob, then move a Casio physical control (mod wheel CC1, pedal CC64, or slider) to MIDI-learn. Use `aseqdump -p "CASIO USB-MIDI"` to inspect raw CC numbers.

*Note*: Ardour sessions live in `~/Ardour/`; global config lives in `~/.config/ardour9` (untracked).
