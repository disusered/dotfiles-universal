---
name: transcribe-recording
description: Transcribe an audio recording (iPhone Voice Memo, meeting capture, any audio file) with Nemotron on Colab and import it into Brain Portal as a transcript Artifact. Use when asked to transcribe a recording, turn audio into a transcript, or make a meeting transcript Artifact.
---

# Transcribe a recording into a Portal Artifact

The pipeline is: **prepare** the audio locally → **run** the Nemotron notebook on a
Colab GPU → **verify** the results ZIP and release the runtime → **import** into
Portal → **verify** the Artifact.

Paths below are absolute because this skill is shared across harnesses; the code
lives in Herding Cats (`~/Development/ME/herding-cats`, written `$CATS` below).
Background, hashes and the reconciliation algorithm are in the Polychrome runbook
`runbooks/meeting-transcription-colab-to-portal`: read it at
`$CATS/polychrome/runbooks/meeting-transcription-colab-to-portal.md`, or through
the Brain Portal connector's `okf_v1_read` (bundle `polychrome`) when the repo is
not open. Follow-up work is in the Portal Notebook "Meeting transcripts & People".

## Pieces

- **Notebook:** `$CATS/utilities/audio-record/benchmark/nemotron-colab-pilot.ipynb`
  (settings and cells explained in the adjacent `README.md`). The repo copy is the
  source of truth. Upload it fresh every run; an older copy in Drive may predate
  fixes.
- **Colab account:** crosquillas@gmail.com (Colab Pro credits; the logo reads
  PRO). Select it by index (`?authuser=1` on 2026-11-05) and confirm the email
  in the account menu; `authuser=<email>` silently opens another account.
- **Import:** `pnpm portalctl transcript import-colab`, run in `$CATS/projects/brain-portal`.
- **Read back:** the Brain Portal MCP tool `transcripts_read`.

## Steps

1. **Prepare.** Pick a recording id `<UTC yyyymmdd-HHMMSS>-<8 hex>` (for Voice
   Memos: the `creation_time` tag plus the first 8 characters of
   `voice-memo-uuid`, from `ffprobe`). In `~/Recordings/Meetings/<id>/`:
   - `source.<ext>`: a byte copy of the original.
   - `meeting.flac`: `ffmpeg -i source.<ext> -ac 1 -ar 16000 -sample_fmt s16 -c:a flac meeting.flac`.
   - `meeting.json`: schema `meeting.audio-import.v1` with the source path, hash,
     device metadata, recipe and FLAC hash (copy the layout of an existing one).

   Done when `meeting.flac` plays from time zero and both hashes are recorded.

2. **Upload.** In Colab: File → Upload notebook, Runtime → Change runtime type →
   A100 with High-RAM, then Connect. Upload the audio through the Files sidebar.
   The browser tool caps an upload at 10 MB, so cut a larger FLAC with
   `split -b 8M -d meeting.flac meeting.flac.part` and rejoin it in a scratch cell
   added under the settings cell:

   ```
   !cat /content/meeting.flac.part00 /content/meeting.flac.part01 > /content/meeting.flac && sha256sum /content/meeting.flac
   CU_PER_HOUR = <rate from the Resources panel>
   CU_BALANCE_START = <available compute units>
   ```

   Done when the printed SHA-256 equals the local `meeting.flac` hash.

3. **Run.** Set `MAX_FULL_RUN_CU` in the full-run cell (Edit → Find and replace),
   focus the machine-check cell and use Runtime → Run cell and below. The notebook
   measures the length itself. Recordings of 60 minutes or less run as one request;
   longer ones, up to 115 minutes, run as two overlapping requests with speaker
   reconciliation. The run stops at the gated cleanup cell by design. Done when the
   reconcile cell prints its word and turn counts and the results ZIP has
   downloaded to `~/Downloads/`.

4. **Verify and release.** Check `unzip -t`, record the ZIP's SHA-256, and confirm
   `meeting-transcript.json`'s `source_sha256` equals the `meeting.flac` hash. Then
   set `RESULTS_DOWNLOADED = True` and run the cleanup cell, or use Runtime →
   Disconnect and delete runtime. A closed tab keeps billing. The tab can stop
   responding to screenshots after the delete; reopen the notebook in a new tab.
   Done when the Connect dropdown → View resources shows "0 active sessions";
   record its available-units figure as the ending balance. The 14-minute Sprint
   Review used 1.13 CU observed, including setup and idle time.

5. **Import.** In `$CATS/projects/brain-portal`:

   ```sh
   pnpm portalctl transcript import-colab --zip <zip> \
     --audio ~/Recordings/Meetings/<id>/meeting.flac \
     --slug <kebab-slug> --title "<title>" --recording-id <id> --actor <harness>
   ```

   `--source-audio` is only needed when the transcribed file differs from the
   playback file. Without `--synthesis`, Portal schedules its own synthesis.

6. **Verify the Artifact** with `transcripts_read`. Done when the revision exists,
   segments span the recording's duration, and the synthesis state is reported
   (ready, or pending in the background). Add the Artifact to the Notebook
   "Meeting transcripts & People" when it belongs to that work.

## Rules

- Speaker numbers are voices within one recording. Assign people in Portal, and
  leave the labels unnamed in the transcript.
- The saved summary is written once from the uncorrected transcript; on noisy
  recordings, call it rough until it is regenerated after speaker identification.
- Report CU readings as observed values; the notebook's CU figures are estimates.
- If a run fails partway, report what completed and the CU readings, and ask
  before rerunning.

## Later

Calling Colab without opening a page (a GPU processing service behind Portal
Artifacts) is an open question. The Colab home page advertises a Colab API,
an MCP server and a CLI for provisioning runtimes. Check whether they run on Pro
credits before designing around them; a hidden Chrome tab driving this skill is
the fallback.
