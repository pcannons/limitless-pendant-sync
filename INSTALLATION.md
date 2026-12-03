# Install Limitless Pendant Sync

Sync a Limitless Pendant to your iPhone, then transcribe its recordings on your Mac. The Bluetooth implementation was tested on firmware **1.1.20**. The quick start supports English transcription and Pendants recording in the default, unencrypted mode.

## What you need

- A Limitless Pendant, an iPhone running iOS 17 or later, and a Mac with Homebrew and Xcode 26 or later. The iPhone app builds from source. Select your own signing team in Xcode.
- [Tailscale](https://tailscale.com/download) installed and connected under the same account on both devices. On the Mac, enable its command-line tool if the `tailscale` command is unavailable.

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

Daily transcripts live in `mac/data/journal/YYYY-MM-DD.md` and decoded audio in `mac/data/audio/`. To use another journal folder, set `PENDANT_JOURNAL_DIR` before starting the Mac services. To transcribe with a larger Whisper model, download a [whisper.cpp model file](https://huggingface.co/ggerganov/whisper.cpp) and set `PENDANT_WHISPER_MODEL` to its path; transcription stays in English. The iPhone keeps pending captures until the receiver verifies the SHA-256 digest and acknowledges storage. Local recordings, models, logs, and transcripts are ignored by Git. Let people know when you record them.

## Optional speaker labels

For speaker turns and names, run the following from the repository root on an Apple silicon Mac. This downloads about 2.4 GB of additional models and builds transcribe.cpp. New recordings use Qwen3-ASR with Whisper as a fallback. Use the Mac journal to assign names to voices. Labels and voiceprints stay on your Mac.

```sh
brew install cmake
./mac/setup.sh --speakers
```

## If the first sync stalls

- **Phone can’t connect:** Open the receiver’s HTTPS address with `/health` appended in iPhone Safari. It should say `ok`. Check Tailscale on both devices, the port, and the Mac receiver Terminal. The Mac journal on port 8766 is for local use.
- **Phone says login refused:** The receiver allows the Tailscale login that owns the Mac. If the phone uses a different login, set `PENDANT_ALLOWED_LOGINS` to the intended phone user’s exact Tailscale login when starting `./mac/start.sh`.
- **Capture arrived, journal is empty:** Check `mac/logs/sync.log`. Clips under three seconds and clips without enough recognized speech are skipped. Speak a full sentence and try again.
- **Recordings stopped arriving:** The app keeps syncing in the background, but iOS stops it once you swipe it away in the app switcher. Open the app again and leave it running.
- **Mac restarted:** Rerun `./mac/start.sh` from the repo. Tailscale remembers the background Serve configuration. Control-C stops the local services.

[Back to the project overview](README.md)
