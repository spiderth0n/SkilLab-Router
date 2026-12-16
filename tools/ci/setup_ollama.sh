#!/usr/bin/env bash
# Install a pinned, CPU-only Ollama on a Linux CI runner, start it, and pull one model.
# Usage: tools/ci/setup_ollama.sh <model>     env: OLLAMA_VERSION (default below), OLLAMA_HOME (default ~/.ollama-ci)
# The binary and the model live under OLLAMA_HOME so actions/cache can keep them between runs.
# GPU runtimes (cuda_v12, cuda_v13, vulkan; ~2.5 GB) are skipped while extracting: CI runners have no GPU.
set -euo pipefail
MODEL="${1:?model, e.g. qwen2.5:0.5b}"
VERSION="${OLLAMA_VERSION:-0.40.22}"
HOME_DIR="${OLLAMA_HOME:-$HOME/.ollama-ci}"
export OLLAMA_MODELS="$HOME_DIR/models"
mkdir -p "$HOME_DIR" "$OLLAMA_MODELS"
if [ ! -x "$HOME_DIR/bin/ollama" ] || ! "$HOME_DIR/bin/ollama" --version 2>/dev/null | grep -q "$VERSION"; then
  echo "Downloading Ollama v$VERSION (CPU parts only)"
  rm -rf "$HOME_DIR/bin" "$HOME_DIR/lib"
  curl -fsSL "https://github.com/ollama/ollama/releases/download/v$VERSION/ollama-linux-amd64.tar.zst" \
    | tar --zstd -x -C "$HOME_DIR" --exclude='lib/ollama/cuda_*' --exclude='lib/ollama/vulkan*' --exclude='lib/ollama/rocm*'
fi
nohup "$HOME_DIR/bin/ollama" serve > "$HOME_DIR/serve.log" 2>&1 &
for _ in $(seq 1 60); do curl -fs http://127.0.0.1:11434/api/version >/dev/null && break; sleep 1; done
curl -fs http://127.0.0.1:11434/api/version || { echo "Ollama did not start"; cat "$HOME_DIR/serve.log"; exit 1; }
echo
"$HOME_DIR/bin/ollama" pull "$MODEL" 2>&1 | tail -n 2
DIGEST=$(curl -fs http://127.0.0.1:11434/api/tags | python3 -c "import json,sys; m=[x for x in json.load(sys.stdin)['models'] if x['name']==sys.argv[1]]; print(m[0]['digest'] if m else '')" "$MODEL")
[ -n "$DIGEST" ] || { echo "model $MODEL not present after pull"; exit 1; }
echo "ollama v$VERSION model $MODEL digest $DIGEST"
if [ -n "${GITHUB_ENV:-}" ]; then
  { echo "OLLAMA_HOST=http://127.0.0.1:11434"; echo "OLLAMA_MODEL=$MODEL"; echo "OLLAMA_MODEL_DIGEST=$DIGEST"; } >> "$GITHUB_ENV"
fi
if [ -n "${GITHUB_STEP_SUMMARY:-}" ]; then
  echo "Ollama v$VERSION, model \`$MODEL\` digest \`$DIGEST\`" >> "$GITHUB_STEP_SUMMARY"
fi
