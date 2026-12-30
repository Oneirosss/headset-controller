#!/usr/bin/env bash
# Builds the voice denoiser used by the microphone chain (needs gcc and the "rnnoise" package).
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
gcc -O3 -Wall -Wextra -fPIC -shared -fvisibility=hidden voice_denoise.c -o voice_denoise.so -lrnnoise -lm
