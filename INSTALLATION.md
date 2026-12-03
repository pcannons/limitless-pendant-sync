# Install Limitless Pendant Sync

Sync a Limitless Pendant to your iPhone and transcribe recordings locally on your Mac, with optional on-computer recording for Mac calls and app audio. The Bluetooth implementation was tested on firmware **1.1.20**. The quick start supports English transcription and Pendants recording in the default, unencrypted mode.

## What you need

- A Limitless Pendant, an iPhone running iOS 17 or later, and a Mac with Homebrew and Xcode 26 or later. The iPhone app builds from source. Select your own signing team in Xcode.
- [Tailscale](https://tailscale.com/download) installed and connected under the same account on both devices. On the Mac, enable its command-line tool if the `tailscale` command is unavailable.
- For the optional Mac menu bar app and on-computer audio recorder: macOS 14.2 or later.

## 1. Start the Mac

Run these commands in Terminal. Setup installs the public Pendant decoder and downloads the English Whisper model and two playback models. The setup script can be rerun.

```sh
git clone https://github.com/pcannons/limitless-pendant-sync.git
cd limitless-pendant-sync
brew install python@3.12 ffmpeg opus whisper.cpp
./mac/setup.sh
tailscale serve --bg --https=8767 http://127.0.0.1:8767
./mac/start.sh
```

Copy the **HTTPS address with port 8767** printed by Tailscale Serve. If Tailscale asks you to enable HTTPS for your network, follow its prompt and rerun the command. You can retrieve the address later with `tailscale serve status`. Keep the Mac awake and the last command running while you sync. Open [the local journal](http://localhost:8766) on the Mac. An empty journal is expected on first launch. [Tailscale Serve documentation](https://tailscale.com/docs/features/tailscale-serve)

## 2. Connect the iPhone

1. Open `ios/PendantSync.xcodeproj` in Xcode. Select the **PendantSync** target, open **Signing & Capabilities**, select your team, and replace the example bundle identifier with a unique one. Xcode can register a personal device with your Apple Account. [Apple developer account help](https://developer.apple.com/help/account/basics/about-your-developer-account)
2. Connect the iPhone, select it as the run destination, and press **Run**. Enable Developer Mode on the phone if Xcode requests it.
3. Open **Pendant**, paste your Mac’s HTTPS address, and tap **Connect to Mac**. The app checks that it can read your journal before connecting to the Pendant. Allow Bluetooth access, bring the Pendant close, and accept the pairing prompt.
4. If the Pendant is already bonded to another device, sync any recordings you want to keep with the previous app first. The Pendant supports one bond at a time. A factory reset can erase unsynced audio. [Pairing and reset guidance](https://github.com/MAkcanca/pendant-cli#first-time-pairing-and-used-pendants)

## 3. Make your first recording

Speak a few sentences near the Pendant, then let the room go quiet. Watch the **Pendant** tab for the download and delivery to the Mac. After transcription, open **Journal** on the phone or look at the Mac journal, which updates on its own. Try searching for a word you said and playing the recording.

Daily transcripts live in `mac/data/journal/YYYY-MM-DD.md` and decoded audio in `mac/data/audio/`. To use another journal folder, set `PENDANT_JOURNAL_DIR`. To transcribe with a larger Whisper model, download a [whisper.cpp model file](https://huggingface.co/ggerganov/whisper.cpp) and set `PENDANT_WHISPER_MODEL` to its path; transcription stays in English. Settings like these go in a file named `mac/.env`, one `NAME=value` per line. `./mac/start.sh` reads it every time the journal starts, and Git ignores it. The iPhone keeps pending captures until the receiver verifies the SHA-256 digest and acknowledges storage. Local recordings, models, logs, and transcripts are ignored by Git. Let people know when you record them.

## Optional speaker labels

For speaker turns and names, run the following from the repository root on an Apple silicon Mac. This downloads about 2.4 GB of additional models and builds transcribe.cpp. New recordings use Qwen3-ASR with Whisper as a fallback. Use the Mac journal to assign names to voices. Labels and voiceprints stay on your Mac.

```sh
brew install cmake
./mac/setup.sh --speakers
```

## Optional: Mac menu bar app and on-computer recording

If you also want a menu bar app for your journal and optional local transcription of Mac calls (Zoom, Meet, FaceTime, Slack, etc.) and Mac app audio (podcasts, videos, talks), build and open `Pendant.app` on macOS 14.2+:

```sh
./mac/setup.sh --mac-audio   # optional: downloads an 87 MB music filter so browser music is skipped
./macos/build.sh             # builds and installs /Applications/Pendant.app
open /Applications/Pendant.app
```

`Pendant.app` starts the Mac journal by itself when you open it and stops it when you quit, so with the app you no longer need `./mac/start.sh` running in Terminal. A journal that is already running, from Terminal or from a launch agent of your own, is used as it is. Right-click the menu bar icon and tick **Open at login** to have the journal back after every restart.

If a different Pendant.app is already in `/Applications`, the script leaves it alone unless you add `--replace`.

You can combine flags in one run (`./mac/setup.sh --speakers --mac-audio`).

### Controlling Mac audio recording

- **Off by default:** `Pendant.app` does not record Mac audio or ask for Microphone / Audio Capture permissions until you explicitly turn recording on.
- **How to toggle it:** right-click the Pendant waveform icon in your macOS menu bar and toggle **Record Mac audio**, or click the **Mac** pill at the top of the journal in the app window or menu bar popover and choose **Turn on Mac recording** or **Turn off Mac recording**. Once it is on, recording starts by itself whenever an app plays sound or uses the microphone.
- **Clear recording indicators:**
  - **Monochrome waveform (grey `Mac` pill in the journal):** Mac recording is off.
  - **Green waveform (green `Mac` pill in the journal):** Mac recording is on and idle.
  - **Orange record dot (`Rec` pill in the journal):** actively recording sound from a Mac app (microphone is off).
  - **Red record dot (`Call` pill in the journal):** actively recording a call together with your microphone.
- **What gets recorded and skipped:** when enabled, each app's audio records from its first sound until 10 seconds of silence (up to 30 minutes per segment, split at quiet moments into <=5-minute journal entries). Spotify and Apple Music are excluded automatically, and with `--mac-audio` installed, mostly-music clips in browsers or other apps are skipped before transcription. Recordings you play back in the journal are left out too, along with any Safari sound during those seconds.
- **What counts as a call:** any app that uses your microphone while recording is on. A video call, dictation, and a voice memo all count, and your microphone is recorded with them. Use `notCalls` below for apps that should not.
- **What is kept:** each piece is saved as `.opus` beside your Pendant recordings, and the raw tracks are deleted once it is in the journal. A recording that fails to transcribe three times stays in `mac/data/mac/` with `.failed` at the end of its name until you delete it.
- **Excluding extra apps:** to exclude another music/media app from recording, or a local dictation tool from being treated as a call, add its bundle identifier:
  ```sh
  defaults write org.example.limitless-pendant-sync.mac notRecorded -array-add com.example.MusicApp
  defaults write org.example.limitless-pendant-sync.mac notCalls -array-add com.example.DictationApp
  ```
- **Permissions and signing:** if your keychain has a single Developer ID or Apple Development certificate, `./macos/build.sh` signs with it automatically; if you have none or multiple certificates, it signs ad hoc so it never picks the wrong cert silently. Pass `SIGN_IDENTITY="Apple Development: ..."` to choose a specific certificate (so macOS keeps audio permissions across rebuilds), or `SIGN_IDENTITY=-` to force ad-hoc signing. Always tell people on a call before recording.

### Optional: Chrome extension for tab titles

To label Chrome recordings with the exact tab title and link (for example, a YouTube talk or Google Meet page):

1. Open `chrome://extensions` in Chrome (or another Chromium browser).
2. Enable **Developer mode** in the top right.
3. Click **Load unpacked** and choose the `chrome/` folder in this repository.

The extension talks only to your local Mac server (`http://127.0.0.1:8766/api/playing`), and the server rejects requests from regular web pages. The extension checks whether Mac recording is on before sending any tab titles or full URLs, the server keeps those notes in `mac/data/playing.jsonl` for one day, and the extension does not run in Incognito windows.

## If the first sync stalls

- **Phone can’t connect:** Open the receiver’s HTTPS address with `/health` appended in iPhone Safari. It should say `ok`. Check Tailscale on both devices, the port, and the Mac receiver Terminal. The Mac journal on port 8766 is for local use.
- **Phone says login refused:** The receiver allows the Tailscale login that owns the Mac. If the phone uses a different login, set `PENDANT_ALLOWED_LOGINS` to the intended phone user’s exact Tailscale login in `mac/.env` and start the journal again.
- **Capture arrived, journal is empty:** Check `mac/logs/sync.log`. Clips under three seconds and clips without enough recognized speech are skipped. Speak a full sentence and try again.
- **Mac recordings aren’t appearing:** Make sure **Record Mac audio** is checked in `Pendant.app` and macOS granted System Audio Recording Only (and Microphone for calls) in **System Settings -> Privacy & Security**. Check `mac/logs/mac.log` for details.
- **Recordings stopped arriving:** The app keeps syncing in the background, but iOS stops it once you swipe it away in the app switcher. Open the app again and leave it running.
- **Mac restarted:** Open `Pendant.app`, or rerun `./mac/start.sh` if you run the journal from Terminal. With **Open at login** ticked, `Pendant.app` brings the journal back by itself. Tailscale remembers the background Serve configuration. Control-C stops a journal started in Terminal, and quitting `Pendant.app` stops one the app started.
- **Pendant.app says your journal can’t open yet:** The screen names the reason and the app keeps trying, so fix what it names and wait. The full output is at the end of `mac/logs/server.log`.

[Back to the project overview](README.md)
