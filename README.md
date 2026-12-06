# DavinciText+

Turn an audio or video file into **word-accurate, editable Text+ captions** for **DaVinci Resolve 21.1.2+ (Free)**.
Everything runs locally: no accounts, no uploads to anyone, no tracking.

## Start

Needs [uv](https://docs.astral.sh/uv/) and ffmpeg: `brew install uv ffmpeg` on macOS,
`winget install astral-sh.uv Gyan.FFmpeg` on Windows (then open a new terminal).

```bash
uvx --from git+https://github.com/VaradDurge/DavinciText-.git davtext       # no clone needed
# or, from a clone:
git clone https://github.com/VaradDurge/DavinciText-.git && cd DavinciText- && uv run davtext
```

Open **http://127.0.0.1:8765**. The first run installs dependencies, and the first transcription downloads the
models (~1.6 GB for `large-v3-turbo`, plus ~360 MB for each language's alignment model). Use `PORT=9000 uv run davtext` to change the port (PowerShell: `$env:PORT=9000; uv run davtext`).

Works on macOS, Windows and Linux. CPU works (on Macs it always runs on the CPU). An NVIDIA GPU is used automatically
on Linux; on Windows the default PyTorch install is CPU-only, so it runs on the CPU there too.

### Hosted UI

**https://opendavinci.vercel.app** serves the same UI. It talks to the engine on `http://127.0.0.1:8765`, so
`uv run davtext` must be running, and the browser will ask once to allow local-network access. Audio still never
leaves your machine. Vercel only hosts the static `davtext/static/` folder (see `vercel.json` / `.vercelignore`).
The engine accepts browser requests only from that exact origin and from local pages; add more origins with
`DAVTEXT_ORIGINS=https://a.example,https://b.example`. Redeploy with `vercel deploy --prod`.

## Use

1. Drop a `wav / mp3 / m4a / mp4 / mov` file.
2. Pick **Words per Text+** (1–6), **timeline frame rate**, **start timecode** (default `01:00:00:00`; write
   `01:00:00;00` for 29.97/59.94 drop-frame), language (auto) and model.
3. **Start**. When it finishes, play the audio: the current caption is shown big and highlighted on the waveform.
   Click a block to select it, drag its edges or middle, nudge ±1 frame, or edit text in the list.
4. Download **resolve_textplus.lua** (plus `captions.srt` and `words.json` as backups).

### In Resolve

1. Set the timeline to **the same frame rate** you chose.
2. Drag a **Text+** from Effects › Titles onto the timeline, style it, stretch it to ~30 s, drag it into the
   **Media Pool** and rename it exactly **`Text+`**.
3. **Workspace › Console**, select **Lua**, paste the script, press Enter. If the console breaks multi-line pastes,
   use `resolve_textplus_oneline.lua` (same script on one line).

The script adds a new video track named "Captions" (existing tracks are untouched), places every caption with
`MediaPool:AppendToTimeline` at its exact frame and length, sets the Text+ `StyledText`, re-reads every
clip's start/end, and prints:

```
[captions] placed 93 of 93 | text set on 93 | timing mismatches: 0
```

If the timeline's real frame rate differs from the one you chose, it rescales the frames and warns. For a
frame-exact result, regenerate the captions at the right rate instead. If the `Text+` clip is missing, it stops and
prints setup steps without changing anything.

## How accuracy is achieved

| Step | What |
|---|---|
| Transcribe | faster-whisper `large-v3-turbo` (or `large-v3`) via WhisperX |
| Word timing | WhisperX forced alignment with a wav2vec2 model per language |
| Silence | Silero VAD trims each word's edges back into detected speech |
| Grouping | Exactly N words per caption. A pause > 0.6 s always starts a new caption. A caption never crosses a sentence end (`. ? !`) if that leaves a lonely word on either side. Punctuation stays on its word. |
| Timing | Starts at the first word's start and ends at the last word's end. Gaps < 0.25 s are closed; larger gaps stay empty. Minimum 0.3 s on screen, never overlapping the next caption. |
| Frames | Exact rationals (23.976 = 24000/1001, 29.97 = 30000/1001, 59.94 = 60000/1001), nearest frame with halves rounded up, start timecode added (NDF or DF), no overlaps after rounding |

Frames are the single source of truth: the Lua script, the SRT (frame → real time) and the test report all come
from the same integers.

## Test mode

Print text, start/end seconds, start/end frames and timecode for every caption, to check against the waveform:

```bash
uv run davtext-cli interview.mp4 --words 2 --fps 29.97 --tc "01:00:00;00" --test --out ./out
uv run davtext-cli out/words.json --words 3 --fps 24 --test       # regroup without re-transcribing
```

The same table is in the web UI under **Test mode**.

## Develop

```bash
uv run pytest            # grouping, pauses, sentence rules, 29.97/DF frame math, SRT
brew install luajit      # optional: also runs the generated Lua against a mock Resolve API
```

`tests/test_lua.py` executes the real generated script (multi-line and one-line) in LuaJIT, Resolve's Lua
engine, with `io/require/package/loadfile/dofile` removed like the Free console. It checks the exact placement
frames, the text, the missing-template stop, the mismatch report and frame-rate rescaling.

| File | Role |
|---|---|
| `davtext/captions.py` | pure logic: cleanup, grouping, timing, frames/timecode, SRT, report |
| `davtext/lua.py` | Resolve Lua script template and one-line variant |
| `davtext/transcribe.py` | WhisperX + alignment + Silero VAD + waveform peaks |
| `davtext/server.py` | FastAPI: upload/job/progress, `/api/build` |
| `davtext/cli.py` | command line and test mode |
| `davtext/static/` | the UI (plain HTML/JS, no build step) |

## Limits

- Jobs live in memory, so restarting the server forgets them (already-downloaded files are unaffected).
- One transcription runs at a time. Long files (30 min+) are fine: audio is decoded once at 16 kHz mono
  (~115 MB per 30 min), and progress is reported per segment.
- Resolve can only stretch a Media Pool Text+ up to its own length, so make the template ~30 s long.
  The script warns if any caption is longer than the template.
