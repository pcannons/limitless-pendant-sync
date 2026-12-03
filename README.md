# Limitless Pendant Sync

<picture>
  <source media="(max-width: 600px)" srcset="docs/images/pendant-and-journal-mobile.webp">
  <img alt="The black Limitless Pendant beside the iPhone journal showing a day timeline and a starred evening conversation with a partner." src="docs/images/pendant-and-journal.webp">
</picture>

Meta acquired Limitless (formerly Rewind), leaving a lot of **Limitless Pendants** sitting in drawers. This turns yours, and optionally your Mac, into **one private, searchable record of your real-world life, solo thoughts, and computer audio**, with **no cloud and no subscription**.

Most people quit journaling, calorie tracking, lifting logs, mood check-ins, and idea capture for the same reason: opening five different apps breaks flow. When you can just talk out loud, and optionally capture the calls and talks on your Mac, everything lands chronologically in plain daily Markdown files (`YYYY-MM-DD.md`) and local `.opus` audio that you can search yourself or hand to whatever AI you trust (Claude, Codex, a local model, or your own scripts).

- **Real world + solo moments (Pendant + iPhone):** speak thoughts as they happen and capture in-person conversations where everyone agrees; your iPhone pulls the audio from the Pendant over Bluetooth and sends it to your Mac over your own Tailscale network.
- **On your computer (optional Mac menu bar app + Chrome extension):** opt in to close the screen-time gap by capturing Mac calls (Zoom, Meet, FaceTime, with both sides including your microphone) and talks/podcasts/videos via Core Audio, automatically labeled with the Chrome tab title and link.
- **Closed circuit by design:** the things worth capturing (raw thoughts, mood, health, and hard conversations) are the exact things you might not want stored in the cloud. Nothing leaves your own hardware and Tailscale VPN unless you choose to pass it to a tool you trust.

**[Set up your Pendant →](INSTALLATION.md)**

## What one continuous local timeline unlocks

- **Capture ideas mid-flow:** think out loud on a walk, in the shower, or right after a YouTube talk or meeting, without pulling out your phone, and find the spark beside the exact page or call that triggered it.
- **Reflection, introspection, and mood over time:** drop a 10-second check-in on how you're feeling or what drained you, then ask your agent at the end of the week what actually correlated with your best and worst days.
- **Zero-friction lifting and calorie logging:** speak a set as you rack the dumbbells or what you ate while cooking; let your agent turn a week of voice notes into progression logs and calorie/macro summaries.
- **Unpack relationship and family conversations:** re-read an important conversation (recorded with consent), listen back to your own tone, or ask an AI you trust to help you spot blind spots and recurring patterns across weeks.
- **One timeline across offline and online:** your calls, podcasts, talks, and real-world day sit side by side in the same plain Markdown folder, ready for Obsidian, `rg`, or your own scripts.

## Your day on your Mac, one click from the menu bar

The optional Mac app keeps the same journal a click away: a quick look under the menu bar icon, or a full window when you want more room. Calls and talks recorded on your Mac land in the same timeline as your Pendant day.

![The Pendant Mac app: a journal window showing Thursday, October 15 with an evening conversation with Clara, a dinner note, and a FaceTime call with Sam, and the same day in a popover under the menu bar icon.](docs/images/mac-app.webp)

## Hands-free tracking, searchable across weeks

Speak a set as you rack the dumbbells. Search for **incline** weeks later to see three Thursdays of progression (Oct 1, Oct 8, and Oct 15), or select any line to play back the original recording.

![The Mac journal shows three recordings matching “incline” across Oct 15, Oct 8, and Oct 1, tracking dumbbell press progression.](docs/images/mac-search.webp)

## How it works

```text
Real world:  Pendant -> Bluetooth -> iPhone -> Tailscale HTTPS -> Mac server (Whisper / Qwen3)
On computer: Mac apps & calls (Pendant.app, opt-in) + Chrome tab context ---> |
                                                                              v
                                                        Daily Markdown + local audio archive
```

- **What you need:** a Limitless Pendant (tested on firmware 1.1.20), an iPhone (iOS 17+), a Mac with Homebrew and Xcode (built from source with a personal Apple account, no App Store download), and [Tailscale](https://tailscale.com) on both devices. The optional Mac menu bar app and audio recorder require macOS 14.2+.
- **Offline-safe sync:** the iPhone fsyncs every flash page to disk before freeing it on the Pendant and holds captures while your Mac is asleep or away, deleting them only after the Mac verifies the SHA-256 digest.

## Always clear when recording is on or off

- **On the Pendant:** check and toggle recording directly from the iPhone app, with offline/paused spans tracked on the daily timeline.
- **On the Mac:** **Record Mac audio** is **off by default**, and no microphone or audio-capture permission is requested until you turn it on. Right-click the menu bar icon, or click the **Mac** pill in the app's journal, to switch it on or off at any time.
- **At-a-glance status indicators:** the menu bar icon changes clearly by state (monochrome waveform when off, green waveform when armed and idle, orange dot while recording Mac app sound, red dot while recording a call with your mic), and the journal's top bar shows a matching live pill (`Mac`, `Rec`, or `Call`). Click the pill to see which apps are being recorded. Inside Pendant.app it also holds the on and off switch.
- **What counts as a call:** any app that uses your microphone while Mac recording is on, so dictation or a voice memo is recorded too unless you exclude that app.

## What you get

- **Background iPhone sync and hardware controls:** syncs while the app is in the background, toggles recording on/off remotely, adjusts LED brightness (with automatic night dimming) and silence timeout, and tracks battery drain, motion, and button-press starred moments.
- **Optional Mac menu bar app and audio recorder (`macos/`):** browse the journal from your menu bar or a desktop window, keep it running without a Terminal window, capture per-app Mac audio and both sides of calls locally with Core Audio process taps, skip Spotify and Apple Music automatically, and optionally filter out browser music with a local audio tagger.
- **Optional Chrome extension (`chrome/`):** checks whether Mac recording is on and, only while it is, reports which tab is playing sound directly to your local Mac server (`127.0.0.1:8766`) so browser recordings include the exact page title and link. The server keeps those tab notes for one day.
- **Cleaner playback, untouched originals:** raw `.opus` audio stays untouched for transcription, while playback runs local denoising, loudness leveling, and optional pause-skipping.
- **Optional local speaker labels:** enable `--speakers` on Apple silicon to split turns with Qwen3-ASR, Sortformer, and WeSpeaker, teach it the voices you hear most, and fix boundaries in a waveform editor.
- **Plain Markdown ready for your agents and notes:** each day lands in `mac/data/journal/YYYY-MM-DD.md` (or any folder via `PENDANT_JOURNAL_DIR`), ready for Obsidian, grep, or any AI agent you point at it:

```markdown
## 15:02 (240s)

**Sam:** Let's freeze the API schema Thursday so mobile can integrate before the weekend.
**You:** Works for me. I'll send the updated payloads right after this call.

<!-- audio: data/audio/2026-10-15/150200-call.opus -->
<!-- from: Mac · call in FaceTime -->

## 18:25 (13s)

**You:** Dinner: grilled salmon, jasmine rice, roasted broccoli, and a spoon of olive oil.

<!-- audio: data/audio/2026-10-15/182500.opus -->

## 19:14 (210s)

**Clara:** When we jump straight into logistics after work, it feels like we're running a checklist instead of actually checking in.
**You:** You're right. I went straight into the weekend schedule without asking how your week actually felt.

<!-- audio: data/audio/2026-10-15/191400.opus -->
```

*The screenshots and this sample use made-up data with optional speaker labels on. Each name is whatever you call that voice; without speaker labels the file holds the text alone.*

## Credits and license

The Bluetooth protocol and capture decoder come from [Mustafa Akcanca's pendant-cli](https://github.com/MAkcanca/pendant-cli). The Mac pipeline and journal build on [Aldrin Jenson's pendant-sync](https://github.com/aldrinjenson/pendant-sync). Local transcription uses [whisper.cpp](https://github.com/ggml-org/whisper.cpp) and optionally [transcribe.cpp](https://github.com/handy-computer/transcribe.cpp).

Released under the [MIT license](LICENSE) with [upstream notices](licenses/) included. Downloaded models and dependencies retain their own licenses.

This is an independent project. It is not affiliated with or endorsed by Limitless or Meta.
