#!/usr/bin/env bash
source "$(dirname -- "${BASH_SOURCE[0]}")/common.sh"
model_dir="$SERVICE_DIR/model"
if [[ -f "$model_dir/.revision" ]] && [[ "$(cat "$model_dir/.revision")" == "$MODEL_REVISION" ]]; then
  for file in config.json preprocessor_config.json special_tokens_map.json tokenizer.json tokenizer.model tokenizer_config.json model.safetensors; do
    [[ -s "$model_dir/$file" ]] || fail "Missing model file $file; remove model/.revision and rerun installation."
  done
  echo 'Pinned model already downloaded.'
  exit 0
fi
[[ ! -e "$model_dir" ]] || fail 'Incomplete model directory: move it aside before retrying installation.'
# A failed download never publishes a partial model. Concurrent installers use separate staging directories.
staging="$(mktemp -d "$SERVICE_DIR/.model-XXXXXX")"
trap 'rm -rf -- "$staging"' EXIT
base="https://huggingface.co/$MODEL_NAME/resolve/$MODEL_REVISION"
for file in config.json preprocessor_config.json special_tokens_map.json tokenizer.json tokenizer.model tokenizer_config.json model.safetensors; do
  curl --fail --location --retry 3 --connect-timeout 15 --max-time 1800 \
    "$base/$file" -o "$staging/$file"
done
echo 'cb9140fae3ac5122c972d37adf83e1248471a38147ad76f8215c8872c6fd8322  tokenizer.json' | (cd "$staging" && sha256sum --check)
printf '%s\n' "$MODEL_REVISION" > "$staging/.revision"
mv -T -- "$staging" "$model_dir"
echo "Downloaded $MODEL_NAME at $MODEL_REVISION"
