# Casio LK-170 piano tools

Install on Arch with `~/.rotz/bin/rotz install /tools/piano`.
Close Qsynth, VMPK and Linthesia first so they cannot overwrite configuration changes.
Run `~/.rotz/bin/rotz link /tools/piano` to install the desktop launchers and
command wrappers. The configuration script merges only the relevant settings
and backs up existing files before changing them.
PianoBooster comes from the AUR; Linthesia is built as a pacman package
from the pinned upstream revision in PKGBUILD. Repeat installs skip that version.
MuseScore provides notation editing, VMPK displays MIDI notes, and Qsynth with
FluidR3 provides optional computer playback. Existing Ardour can record MIDI.

## Practice through the Casio

Power on the LK-170 and connect its USB-B port. Select `CASIO USB-MIDI`
as MIDI input and output in PianoBooster and Linthesia. Numeric ALSA port IDs
can change; use `aconnect -l` to inspect them. Linthesia songs are installed
under `/usr/share/linthesia/music`.

Leave keyboard Local Control on and disable application input echo when
available. If the app echoes your notes back, select FUNCTION → Local → OFF
on the Casio to prevent doubled notes. Restore Local ON for standalone playing.
Use FUNCTION → Keybd Ch to set transmission to channel 1.
Navigation channels are adjacent left/right parts; FUNCTION → Navi. Ch selects
the right channel and the preceding channel becomes the left. Match the song's
channels when using this feature; key-light behavior needs a live hardware test.

For computer sound, load `/usr/share/soundfonts/FluidR3_GM.sf2` in Qsynth or
PianoBooster's FluidSynth setup. Use PipeWire/PulseAudio output and send MIDI
to the software synth instead of the Casio. Qsynth is not autostarted.

The installed Qsynth menu entry runs `qsynth-casio`: it starts Qsynth with the
saved FluidR3/PulseAudio settings and connects only the Casio. Connect the
keyboard before opening it. If reconnected later, run
`aconnect 'CASIO USB-MIDI:0' 'FLUID Synth (Qsynth):0'`.
Alternatively, start FluidSynth directly as a PipeWire ALSA sequencer client:
`fluidsynth -a pipewire -m alsa_seq /usr/share/soundfonts/FluidR3_GM.sf2`
Turn Local Off or lower the Casio volume for computer-only sound.
VMPK uses ALSA input/output to the Casio, with Omni input enabled and Thru off.
Clicking VMPK keys sends MIDI to the Casio; physical key input should highlight
its on-screen keys without echoing the same notes back.

## PianoBooster rendering

The desktop entry and `~/.local/bin/pianobooster` force `QT_QPA_PLATFORM=xcb`.
Native Wayland reproduced a transparent score showing the wallpaper. The
release clears its OpenGL surface with alpha zero (`src/GlView.cpp`). XWayland
produced an opaque score, including note glyphs during Listen-mode playback.
Black background and green staff are intentional application colors.
`LIBGL_ALWAYS_SOFTWARE=1` was tested separately and did not improve the XWayland
result; it is not part of the fix.

## Linthesia lighting limitation

Linthesia's Learning/You Play modes suppress scheduled note events for the
practice track. They send a matching note only after the player presses it.
There is no separate next-key lighting stream in the pinned release.
Automatic tracks send ordinary Note On/Off messages on the MIDI file's channels.

Set Casio `Keylight=On` and `Navi. Ch=04` for guide channels 3 and 4.
The manual documents navigation guidance, but physical LED response must be
confirmed on the keyboard. An automatic track can provide follow-along output.
For graded practice plus guidance, duplicate the melody into an automatic
guide track on channel 4 and keep the original practice track on channel 1.
Mute navigation-channel sound on the Casio if the guide should be visual only.
This workaround still requires confirmation of the keyboard's LED behavior.

Run `python ~/.dotfiles/tools/piano/make-guide-example.py` to create
`~/Music/Piano/Casio-CDEF-guide.mid`. Open it in Linthesia and set the **Practice**
track to **Learning**, and **Guide** to **Played Automatically**. The guide uses
channel 4, while the practice track uses channel 1. This is a four-note exercise
for testing the workaround, not a global guide-output feature for arbitrary songs.

For downloaded piano MIDI arrangements, inspect and convert them without
altering the original:

```bash
python ~/.dotfiles/tools/piano/add-guide-tracks.py input.mid --list
python ~/.dotfiles/tools/piano/add-guide-tracks.py input.mid output-guide.mid --tracks 0
```

Track indexes are zero-based. One selected track creates practice channel 1
and guide channel 3; two selected tracks use practice channels 1/2 and guides
3/4. Keep Casio `Navi. Ch=04`. Use Learning for Practice and Played Automatically
for Guide in Linthesia. The converter checks note balance and keyboard range,
preserves note timing and tempo, and refuses to overwrite existing files.
It does not infer separate hands from a combined piano track.

## Validation (2026-11-03)

- PianoBooster: reproduced transparency under native Wayland; opaque background,
  staff, noteheads and scrolling playback verified under XWayland without software GL.
- VMPK: verified actual ALSA subscriptions in both directions to the Casio.
- Linthesia: isolated automatic-playback capture verified Note On/Off on the
  original practice/guide channels. Learning-mode suppression is established by
  source inspection, not a confirmed runtime comparison. Keyboard size is 61.
- Qsynth: captured its isolated audio stream. Baseline RMS 0, test-note RMS
  0.007889 (peak 0.045566), and post-note-off RMS about 2.7e-9.
- Actual physical-key input, audible speaker output, and guide lights require
  the player's observation; startup or route checks alone do not establish them.

Confirm input with VMPK or `aseqdump -p 'CASIO USB-MIDI'` while playing.
Verify note-off events, song playback, practice tracking, and absence of doubled
or stuck notes in each learning app.

Reference: [Casio LK-170 manual](https://www.casio.com/content/dam/casio/global/support/manuals/electronic-musical-instruments/pdf/008-en/w/Web_LK260_175-ES-1A_EN.pdf), pages EN-33–35.
