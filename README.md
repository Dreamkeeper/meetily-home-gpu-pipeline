# Meetily + home GPU meeting pipeline

Record meetings on a laptop with a [Meetily](https://github.com/Zackriya-Solutions/meetily) fork, transcribe them live and after the call on a GPU machine at home, and turn them into cleaned transcripts, notes, tasks and cross-meeting context in a Markdown folder (works well as an Obsidian vault).

Speech recognition and speaker separation run on your own hardware. Only the notes step uses Claude (Claude Code CLI, headless).

Built for mostly-Russian meetings with English and Chinese parts (e.g. calls with suppliers through an interpreter), but the language set is configurable.

## What it does

- **Live transcription on a remote GPU:** Meetily's "Remote Whisper" engine sends each speech segment through an SSH tunnel to a desktop GPU (Whisper large-v3). The laptop's GPU stays idle; local Parakeet is the fallback when the GPU box is offline. Translate mode translates only Chinese into English and keeps Russian and English as spoken.
- **Post-call transcript:** pyannote community-1 diarization, then per-chunk language detection (ru/en/zh) and routing: Russian → GigaAM-v3, English/Chinese → Whisper large-v3, with a hallucination filter.
- **Who is who:**
  - Meetily saves a stereo file (L = your mic, R = call audio), which identifies the owner together with a voice-profile match.
  - Voice profiles of colleagues name the other speakers.
  - **Naming voices:** after a meeting with unnamed voices, a small popup (it never takes focus) offers «Назвать». The window lists every speaker with minutes spoken, sample phrases and a ▶ button that plays 8 s of their voice; pick a name from the meeting's attendees and known voices, type one, or paste one (Ctrl+V on any keyboard layout, or right-click → «Вставить»). Saving re-renders the transcript and remembers every voice with at least 30 s of speech for later meetings. With `cloud_text` on, the notes wait up to `speaker_wait_min` minutes (default 10) for the names; «Позже» or saving ends the wait. Later at any time: `python client\speakers_ui.py` (newest meeting with unnamed voices), `python client\speakers_ui.py "<transcripts folder>"`, or `python client\speakers_ui.py pending` for the list.
  - An optional Bitrix24 calendar lookup supplies the invited participants, through an incoming webhook or, where webhooks are switched off, a BitrixTasks-style MCP server reached with an mcp-remote sign-in (`client/secrets/README.md`). A calendar outage never holds a meeting back: the lookup retries on its own schedule.
- **Notes and memory:** Claude writes `cleaned.md` and `notes.md` per meeting, then rolls each meeting into `INDEX.md`, `tasks.md` (open/closed tasks with stable IDs), `glossary.md`, `people.md` and `projects/*.md`. Glossary terms are fed back as Whisper hotwords.
- **Partner calls** (at least 25% English speech): a plain-text English summary for the other side (`summary-en.txt`, WeChat-ready, only what was said openly) arrives as a separate Telegram message to copy. Internal Chinese side conversations get their own files: `zh-chatter-transcript.md` (original + Russian) and `zh-chatter-summary.md`.
- **Share PDFs:** one PDF per meeting, named after the meeting (`<date time> <title>.pdf`), in `share_dir` outside the vault: notes, the Chinese-chatter summary and the cleaned transcript, without Obsidian syntax. Rendered by headless Microsoft Edge and refreshed when the notes are edited. Easy to send to colleagues instead of many files all called `notes.md`.
- **Daily stand-ups** (matched by calendar or meeting name, `daily_name_contains`) get a short mode: per-person status, blockers and task changes on a cheaper model (`daily_model`, default Sonnet), and a roll-up that only updates `tasks.md`, `INDEX.md` and explicit project decisions.
- **Automation:**
  - A watcher on the laptop picks up finished recordings and renames each meeting folder after its topic.
  - It sends Telegram notifications when a meeting is ready and when one fails, and handles Claude usage limits (waits for the reset or switches to a second account).
  - When a call starts (Zoom, or any app listed in `call_apps`, starts using the microphone) and Meetily isn't recording, a small always-on-top window (not a Windows toast, so Do Not Disturb doesn't hide it; it never takes focus) offers a one-click "Записать" (start recording). The calendar event running at that moment, if any, names the recording; ad-hoc calls get the reminder too.

```
LAPTOP                                              GPU BOX (e.g. desktop with an NVIDIA card)
──────                                              ──────────────────────────────────────────
Meetily fork ── live segments ── SSH tunnel ──────► server/service.py  /v1/live/transcribe
  audio.mp4 + audio_stereo.mp4                         127.0.0.1:8765 (localhost only)
client/watcher.py ── finished recording ──────────► jobs: diarization + language routing + ASR
  render → Claude notes → folder rename → roll-up
  → Telegram; call-start reminders; tunnel keeper
```

## Single-PC mode

One Windows PC with its own NVIDIA GPU (or, slower, without one: see CPU mode below) can run everything: set `"mode": "single_pc"` in `client\config.json` (start from `client\config.single_pc.example.json`).

- The watcher, the call reminder's pre-warm and Meetily's Remote Whisper engine all call the service at `http://127.0.0.1:8765` directly. Nothing starts SSH, even while the service is down: the watcher just retries.
- No SSH server, Tailscale, port forwarding or inbound firewall rule is needed. The service still listens on loopback only.
- The client reads the job token from `server\service_token.txt` when `client\secrets\service_token.txt` is absent.
- `"cloud_text": false` (the example's default) stops after the local transcript: no Claude notes, roll-ups, partner summaries or voice notes, so no meeting text leaves the PC. Set it to `true` to add the Claude steps (transcript text only, never audio).
- Setup: the GPU-box steps and the laptop steps below on the same PC, without the SSH alias. Meetily's Remote Whisper URL is `http://127.0.0.1:8765`. A Russian guide and a ready Claude Code install prompt are in `README.ru.md` and `docs/install-single-pc.ru.md`.
- `python client\tests\test_single_pc.py` checks the mode with a fake service and a synthetic recording (no GPU needed).

## CPU mode (no NVIDIA GPU)

A PC without an NVIDIA GPU can still transcribe after the call: copy `server\config.cpu.example.json` to `server\config.json`. The same `uv sync` works (CUDA builds of PyTorch run on a CPU).

- Diarization (pyannote) runs with a coarser sliding window (`diarization_step` 0.25 instead of 0.1), Whisper runs in int8 with the `small` model for language detection and the English/Chinese parts, and the Whisper reference pass is off. Russian still goes to GigaAM-v3.
- No live text from this service during a call: the live endpoints answer 503, so leave Meetily on its built-in engine (Parakeet) instead of Remote Whisper.
- Measured on a Ryzen 5 7640U laptop (6 cores, 2026-12-04) with a synthetic 10-minute stereo meeting (4 Russian voices and some English) sent through the service: 6.5 minutes from upload to result, of which diarization 208 s and transcription 182 s; peak memory about 3 GB. Expect roughly 40 minutes for an hour-long meeting on a similar CPU. For comparison: with the default window step diarization alone took 603 s; transcription took 417 s with Whisper `medium` and 669 s with `large-v3-turbo`.
- Checked on three real meetings (16–40 min, 3–11 speakers, one with Russian and Chinese through an interpreter): CPU diarization found the same speakers as the GPU run and assigned 1.8–4.6% of the speech differently; it took 0.28–0.37 of the meeting's length.
- A faster alternative was tried and rejected: sherpa-onnx with TitaNet-small embeddings was 2.4–3.7x faster than CPU pyannote, but on the same real meetings no single clustering threshold worked (from 8 to 143 speakers instead of 3–11, up to 48% of the speech misassigned at the best-looking setting for another meeting), and even with the number of speakers given it merged two people in two of the three meetings.
- Settings in `server\config.json`: `whisper_model` (`small`; `medium` or `large-v3-turbo` for better English and Chinese, much slower), `diarization_step` (0.25; 0.5 is faster but may merge speakers who say little), `whisper_reference` (`false`).
- Voice profiles made in CPU mode and in GPU mode are compatible: both use the same pyannote embeddings.

## Requirements

- **GPU box:**
  - Windows with an NVIDIA GPU, about 8 GB of free VRAM or more (tested on an RTX 4060 Ti 16 GB); without one, see CPU mode;
  - `uv`, `ffmpeg`, `git`, and an OpenSSH server;
  - reachable from the laptop, e.g. over Tailscale.
- **Laptop:**
  - Windows, Python 3.11, `ffmpeg`, and an SSH client with a key for the GPU box;
  - Claude Code CLI;
  - optional: a Telegram bot, and a Bitrix24 incoming webhook or MCP server.
- **A Hugging Face account** with the conditions of `pyannote/speaker-diarization-community-1` accepted (first model download only).

## Setup

### GPU box (normal, non-admin PowerShell)
1. Clone this repo; the Meetily submodule isn't needed here.
2. In `server\`: `uv sync --python 3.12`.
3. Download the diarization model once: `.venv\Scripts\hf.exe auth login`. The service then runs offline with `HF_HUB_OFFLINE=1`.
4. Put a random token into `server\service_token.txt`, for example from `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
5. `server\install_autostart.ps1` installs a watchdog task and a Startup entry. Logs: `server\service.out.log`, `server\service.err.log`.
6. Updates: `git pull`, or `server\update.ps1`, which pulls, re-syncs packages and restarts only when no job is running. A read-only GitHub deploy key works well for pulling a private fork.

### Laptop (normal, non-admin PowerShell)
1. Install the Python packages from a normal terminal: `pip install requests numpy markdown` (with the standard Python installer's tkinter). (Not from the Claude desktop app's terminal: it redirects `AppData`, so the scheduled watcher wouldn't see packages installed with `--user`.)
2. Add an SSH host alias for the GPU box, e.g. `gpu-box`, using key authentication.
3. Install the Claude Code CLI and log in.
   - Optional second account for usage-limit fallback: `$env:CLAUDE_CONFIG_DIR="$env:USERPROFILE\.claude-fallback"; claude`, then `/login`.
4. Copy `client\config.example.json` to `client\config.json` and edit it: paths, `ssh_host`, `owner_name`, Claude accounts.
5. Copy `client\reminder_rules.example.json` to `client\reminder_rules.json`. Optional: add call apps (`Telegram.exe`, `Weixin.exe`, …) and meeting series that shouldn't trigger reminders.
6. Secrets: see `client\secrets\README.md` for the service token, and optionally the Bitrix24 webhook and the Telegram bot.
7. Run `client\install_autostart.ps1`. It installs the watcher task and the `meetily-record:` link handler used by reminders. Log: `client\state\watcher.log`.

### Meetily fork (laptop)
**Version 0.4.1 of the fork offers updates from the official Meetily project. Don't accept them:** they replace the fork with the stock app, which has no Save Separate Channels or Remote Whisper. Install 0.5.1 or later by hand once; from then on the app checks this fork's own releases.

Prebuilt: download `meetily_*_x64-setup.exe` from [the fork's releases](https://github.com/Dreamkeeper/meetily/releases/latest), check its SHA-256 against the release notes, install it (it is unsigned, so SmartScreen warns) and continue at step 4. To build it yourself:

1. Run `meetily-build\install_toolchain.ps1`. It installs Rust, CMake, LLVM, VS Build Tools (C++), the Vulkan SDK and pnpm. Machine-wide installers show UAC prompts.
2. Run `git submodule update --init`, then `meetily-build\build_fork.ps1`.
3. Install `meetily\target\release\bundle\nsis\meetily_*_x64-setup.exe`.
   To publish an update, build with `TAURI_SIGNING_PRIVATE_KEY` set, run `meetily-build\make_feed.ps1 <installer>` and upload the installer and `latest.json` to a release of the fork marked Latest. Installed apps accept only updates signed with the key whose public half is in `tauri.conf.json`.
4. In Meetily, turn on Settings → Recording → **Save Separate Channels**.
5. Select Settings → Transcription → **Remote Whisper**, URL `http://127.0.0.1:18765` (the watcher keeps the tunnel open), then click **Use**.
6. For translation, use the 🌐 language button: "Auto Detect (Translate to English)".

The fork ([Dreamkeeper/meetily](https://github.com/Dreamkeeper/meetily), branch `dreamkeeper-build`) adds the following. Some parts were proposed upstream: [#823](https://github.com/Zackriya-Solutions/meetily/pull/823) (separate channels), [#832](https://github.com/Zackriya-Solutions/meetily/pull/832) (duration).
- separate mic/system channels;
- a real `duration_seconds`;
- system audio that follows output-device changes, plus the mic returning to the headset after a Bluetooth drop-out (Windows);
- `--start-recording --meeting-name=…`;
- the Remote Whisper engine;
- no stolen focus on Windows: Tao's Alt-key fallback for taking the foreground is removed (`vendor/tao`), external start/stop commands don't activate the window, and `--background` starts Meetily hidden and unfocused.

## Customizing

- **Languages:** `LANGS` in `server/pipeline.py` and `LIVE_TRANSLATE_LANGS` in `server/service.py`.
- **Notes language, structure and conventions:** `client/notes_prompt.md` and `client/rollup_prompt.md`. They are written for Russian-language notes.
- **Owner detection threshold, voice-matching thresholds:** `client/render.py` and `client/voices.py`.
- **Speaker-naming popup:** `speaker_prompt` (default `true`) and `speaker_wait_min` (default `10`; `0` lets the notes start at once) in `client/config.json`.

## Gotchas

- **whisper-rs-sys + LLVM 23:** bindgen 0.69 produces an empty `whisper_full_params`. `build_fork.ps1` uses libclang 18 from the PyPI `libclang` wheel. That wheel has no clang headers and libclang 18 ignores `%INCLUDE%`, so the script passes LLVM's resource headers and the vcvars64 include paths through `BINDGEN_EXTRA_CLANG_ARGS`; otherwise bindgen falls back to Linux-only bundled bindings ("attempt to compute `12_usize - 16_usize`, which would overflow").
- **ONNX Runtime 1.22.0 download returns 404** (checked 2026-12-03). The build verifies `frontend\src-tauri\binaries\onnxruntime\` by the SHA-256 values in `build\onnxruntime.rs`, so a copy from an earlier build or from the release installer can be placed there.
- **Public builds:** set `CARGO_HOME` outside your user profile and `RUSTFLAGS=--remap-path-prefix=...`, otherwise panic messages in the binary carry `C:\Users\<you>\...` paths.
- **winget downloads can stall** on Delivery Optimization. Set winget's downloader to `wininet`.
- **Over SSH to a Windows GPU box,** the shell is cmd and isn't elevated. Call `uv.exe` by its full path, because the WinGet link fails there.
- **`git pull` over SSH hangs inside an SSH session** when git uses Windows' OpenSSH `ssh.exe`. Clone with Git's bundled ssh: `git clone -c core.sshCommand="'C:/Program Files/Git/usr/bin/ssh.exe' -o BatchMode=yes" …`.
- **torchcodec doesn't work on Windows,** so audio goes to pyannote as in-memory waveforms.
- **whisper large-v3-turbo can't translate:** it produces gibberish. Live translation uses full large-v3.
- **The GPU box frees Whisper after 10 idle minutes.** A cold load takes up to about a minute; Meetily queues live segments meanwhile, and the call reminder pre-warms the model.
- **Call detection** reads Windows' microphone privacy records (`CapabilityAccessManager\ConsentStore\microphone`): an app holds the mic while its `LastUsedTimeStop` is 0. A call joined without computer audio isn't detected.
- **Stereo owner detection** needs a voice match, because people sitting next to you are heard through your mic too.
- **Upstream Meetily's `duration_seconds`** is the end of the last live-transcript segment, not the real length. The fork fixes it, and the watcher measures the file anyway.

## License

MIT for the code in this repository. Meetily is MIT-licensed (see the submodule). Model licenses apply separately: pyannote community-1, GigaAM-v3 (MIT), Whisper (MIT).
