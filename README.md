# Limitless Pendant Sync

<picture>
  <source media="(max-width: 600px)" srcset="docs/images/pendant-and-journal-mobile.webp">
  <img alt="The black Limitless Pendant beside the iPhone journal showing a day timeline and a starred evening conversation with a partner." src="docs/images/pendant-and-journal.webp">
</picture>

Meta acquired Limitless (formerly Rewind), leaving a lot of **Limitless Pendants** sitting in drawers. This gives yours a second life with **no cloud and no subscription**: your iPhone syncs audio from the Pendant over Bluetooth, sends it to your Mac over your own Tailscale network, and your Mac transcribes it locally into plain daily Markdown files you own.

**[Set up your Pendant →](INSTALLATION.md)**

## Why keep it as local Markdown

Once every day is a plain Markdown file on your Mac, you can hand that folder to whatever AI or agent you actually trust (Claude, Codex, a local model, or your own scripts) instead of being locked into Meta's cloud.

- **Hands-free daily logging:** speak a gym set between rests or what you ate while cooking, with no phone out and no app to open. Let your agent turn the week's transcripts into a workout log or nutrition summary, or search them yourself.
- **Partner and family reflections:** re-read an important conversation afterward, listen back to hear your own tone, or ask an AI you trust to help you unpack what you missed.
- **Closed circuit by design:** those are the exact moments you don't want sitting on someone else's servers. Everything stays on your own hardware and Tailscale VPN unless you choose to pass it to a tool of your choice.

## Hands-free tracking, searchable across weeks

Speak a set as you rack the dumbbells. Search for **incline** weeks later to see three Thursdays of progression (Oct 1, Oct 8, and Oct 15), or select any line to play back the original recording.

![The Mac journal shows three recordings matching “incline” across Oct 15, Oct 8, and Oct 1, tracking dumbbell press progression.](docs/images/mac-search.webp)

## How it works

```text
Pendant -> Bluetooth -> iPhone -> Tailscale HTTPS -> Mac (Whisper / Qwen3) -> Daily Markdown + audio archive
```

- **What you need:** a Limitless Pendant (tested on firmware 1.1.20), an iPhone (iOS 17+), a Mac with Homebrew and Xcode (built from source with a personal Apple account, no App Store download), and [Tailscale](https://tailscale.com) on both devices.
- **Offline-safe sync:** the iPhone fsyncs every flash page to disk before freeing it on the Pendant and holds captures while your Mac is asleep or away, deleting them only after the Mac verifies the SHA-256 digest.

## What you get

- **Background iPhone sync and hardware controls:** syncs while the app is in the background, toggles recording on/off remotely, adjusts LED brightness (with automatic night dimming) and silence timeout, and tracks battery drain, motion, and button-press starred moments.
- **Cleaner playback, untouched originals:** raw `.opus` audio stays untouched for transcription, while playback runs local denoising, loudness leveling, and optional pause-skipping.
- **Optional local speaker labels:** enable `--speakers` on Apple silicon to split turns with Qwen3-ASR, Sortformer, and WeSpeaker, teach it the voices you hear most, and fix boundaries in a waveform editor.
- **Plain Markdown ready for your agents and notes:** each day lands in `mac/data/journal/YYYY-MM-DD.md` (or any folder via `PENDANT_JOURNAL_DIR`), ready for Obsidian, grep, or any AI agent you point at it:

```markdown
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
