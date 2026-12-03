#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077

SPEAKERS=0
MAC_AUDIO=0
for arg in "$@"; do
    case "$arg" in
        --speakers) SPEAKERS=1 ;;
        --mac-audio) MAC_AUDIO=1 ;;
        *) echo "Usage: ./mac/setup.sh [--speakers] [--mac-audio]" >&2; exit 2 ;;
    esac
done
missing() {
    echo "Install the Homebrew prerequisites in INSTALLATION.md first (missing $1)." >&2
    exit 1
}
for tool in python3.12 git ffmpeg ffprobe whisper-cli; do
    command -v "$tool" >/dev/null || missing "$tool"
done
python3.12 -c 'import ctypes.util, sys; sys.exit(not ctypes.util.find_library("opus"))' || missing opus

checkout() {
    local url=$1 revision=$2 dest=$3
    if [[ ! -d "$dest/.git" ]]; then
        git init -q "$dest"
        git -C "$dest" remote add origin "$url"
    fi
    if [[ "$(git -C "$dest" rev-parse --verify HEAD 2>/dev/null || true)" != "$revision" ]]; then
        git -C "$dest" fetch --depth 1 origin "$revision"
        git -C "$dest" checkout -q --detach "$revision"
    fi
}

download() {
    local url=$1 file=$2 digest=$3
    if [[ -f "$file" ]] && [[ "$(shasum -a 256 "$file" | cut -d ' ' -f 1)" == "$digest" ]]; then return; fi
    curl -fL --retry 3 -o "$file.part" "$url"
    if [[ "$(shasum -a 256 "$file.part" | cut -d ' ' -f 1)" != "$digest" ]]; then
        echo "Checksum mismatch for $file. Rerun setup to download it again." >&2
        exit 1
    fi
    mv "$file.part" "$file"
}

mkdir -p models vendor
python3.12 -m venv .venv
checkout https://github.com/MAkcanca/pendant-cli.git 5e0eace94042096a74944861cc4d60060cd3aa8f vendor/pendant-cli
.venv/bin/python -m pip install -e 'vendor/pendant-cli[opus]' grpcio-tools numpy scipy soundfile 'sherpa-onnx>=2.0.1'
.venv/bin/python vendor/pendant-cli/scripts/gen_proto.py
.venv/bin/pendant decode --help >/dev/null

sherpa=https://github.com/k2-fsa/sherpa-onnx/releases/download
download https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-base.en.bin models/ggml-base.en.bin a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002
download "$sherpa/asr-models/silero_vad.onnx" models/silero_vad.onnx 9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6
download "$sherpa/speech-enhancement-models/dpdfnet_baseline.onnx" models/dpdfnet_baseline.onnx debaf0e8893479fca91b8b4c1eae8db195aa8980ccc9012f5809fde2b738151a

if [[ "$SPEAKERS" == 1 ]]; then
    command -v cmake >/dev/null || { echo "Install CMake with brew install cmake." >&2; exit 1; }
    checkout https://github.com/handy-computer/transcribe.cpp.git 275cd50d2c4104c204009a197ac091b9687668e5 transcribe.cpp
    cmake -S transcribe.cpp -B transcribe.cpp/build -DCMAKE_BUILD_TYPE=Release
    cmake --build transcribe.cpp/build --target transcribe-cli -j 4
    mkdir -p models/speakers
    hub=https://huggingface.co/handy-computer
    download "$hub/Qwen3-ASR-1.7B-gguf/resolve/main/Qwen3-ASR-1.7B-Q8_0.gguf" models/Qwen3-ASR-1.7B-Q8_0.gguf 9a0d81792dfea2d5f278b8a63deb3ea6e02139ce42c2301f32ea19c4f77526b7
    download "$hub/diar_streaming_sortformer_4spk-v2.1-gguf/resolve/main/diar_streaming_sortformer_4spk-v2.1-F16.gguf" models/speakers/sortformer-4spk-v2.1-F16.gguf 62faec7b99ad23e323087597604b50728abe85089b6364970b019a845547bf99
    download "$sherpa/speaker-recongition-models/wespeaker_en_voxceleb_resnet34_LM.onnx" models/speakers/wespeaker_en_voxceleb_resnet34_LM.onnx e9848563da86f263117134dfd7ad63c92355b37de492b55e325400c9d9c39012
fi

if [[ "$MAC_AUDIO" == 1 ]]; then
    ced_dir=models/sherpa-onnx-ced-small-audio-tagging-2024-04-19
    ced_hub=https://huggingface.co/k2-fsa/sherpa-onnx-ced-small-audio-tagging-2024-04-19/resolve/main
    mkdir -p "$ced_dir"
    download "$ced_hub/model.onnx" "$ced_dir/model.onnx" 75f880efd4a3d3c4ca4011a83d7d35b00397597286f1217f0458342febafa392
    download "$ced_hub/class_labels_indices.csv" "$ced_dir/class_labels_indices.csv" cdd1049833c4b86127c2773ac0d14a2754b6a6d0d1798002ed5c66e699708429
fi
echo "Setup complete. Start the receiver with ./mac/start.sh from the repository root."
