#!/usr/bin/env bash
set -Eeuo pipefail
umask 022

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_TAG="b10408"
RUNTIME_ARCHIVE="llama-${RUNTIME_TAG}-bin-ubuntu-x64.tar.gz"
RUNTIME_URL="https://github.com/ggml-org/llama.cpp/releases/download/${RUNTIME_TAG}/${RUNTIME_ARCHIVE}"
RUNTIME_SHA256="1740bcd80278d23c39130af4ba9ef9f11d867938ade7fb05b663db95752dbd6e"
MODEL_URL="https://huggingface.co/Qwen/Qwen3-4B-GGUF/resolve/main/Qwen3-4B-Q4_K_M.gguf?download=true"
MODEL_SIZE="2497280256"
MODEL_SHA256="7485fe6f11af29433bc51cab58009521f205840f5b4ae3a32fa7f92e8534fdf5"

VENDOR_DIR="${ROOT}/.vendor"
RUNTIME_DIR="${ROOT}/config/includes.chroot/usr/local/lib/ratan-ai"
MODEL_DIR="${ROOT}/config/includes.chroot/usr/local/share/ratan-ai/models"
MODEL_FILE="${MODEL_DIR}/Qwen3-4B-Q4_K_M.gguf"
DOC_DIR="${ROOT}/config/includes.chroot/usr/share/doc/ratan-ai"

CURL_OPTS=(--fail --location --proto '=https' --proto-redir '=https' --tlsv1.2 --retry 5 --retry-all-errors)

require_command() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Required command not found: $1" >&2
    exit 2
  }
}

verify_runtime() {
  [[ -x "${RUNTIME_DIR}/llama-server" && -x "${RUNTIME_DIR}/llama-cli" ]]
}

verify_model() {
  [[ -f "$MODEL_FILE" ]] || return 1
  [[ "$(stat -c '%s' "$MODEL_FILE")" == "$MODEL_SIZE" ]] || return 1
  printf '%s  %s\n' "$MODEL_SHA256" "$MODEL_FILE" | sha256sum --check --status
}

write_model_sha256_atomic() {
  local tmp_sha
  tmp_sha="$(mktemp "${MODEL_DIR}/.sha256.XXXXXX")"
  printf '%s  %s\n' "$MODEL_SHA256" "Qwen3-4B-Q4_K_M.gguf" > "$tmp_sha"
  chmod 0644 "$tmp_sha"
  mv -f "$tmp_sha" "${MODEL_FILE}.sha256"
}

_EXTRACT_DIR=""
_STAGE_DIR=""
_BACKUP_DIR=""

cleanup_runtime() {
  [[ -n "${_EXTRACT_DIR}" ]] && rm -rf "${_EXTRACT_DIR}"
  [[ -n "${_STAGE_DIR}" ]] && rm -rf "${_STAGE_DIR}"
  if [[ -n "${_BACKUP_DIR}" && -d "${_BACKUP_DIR}" && ! -d "${RUNTIME_DIR}" ]]; then
    mv "${_BACKUP_DIR}" "${RUNTIME_DIR}"
  fi
  _EXTRACT_DIR=""
  _STAGE_DIR=""
}

stage_runtime() {
  local archive archive_partial doc_tmp extracted
  local so_files=()
  archive="${VENDOR_DIR}/${RUNTIME_ARCHIVE}"
  archive_partial="${archive}.partial"
  mkdir -p "$VENDOR_DIR" "$(dirname "$RUNTIME_DIR")" "$DOC_DIR"

  if ! [[ -f "$archive" ]] || ! printf '%s  %s\n' "$RUNTIME_SHA256" "$archive" | sha256sum --check --status; then
    rm -f "$archive_partial"
    curl "${CURL_OPTS[@]}" --output "$archive_partial" "$RUNTIME_URL"
    printf '%s  %s\n' "$RUNTIME_SHA256" "$archive_partial" | sha256sum --check --status
    mv -f "$archive_partial" "$archive"
  fi
  printf '%s  %s\n' "$RUNTIME_SHA256" "$archive" | sha256sum --check --status

  _EXTRACT_DIR="$(mktemp -d "${VENDOR_DIR}/extract.XXXXXX")"
  _STAGE_DIR="$(mktemp -d "$(dirname "$RUNTIME_DIR")/.ratan-ai-stage.XXXXXX")"
  _BACKUP_DIR=""
  trap cleanup_runtime EXIT RETURN

  tar -xzf "$archive" -C "$_EXTRACT_DIR"
  extracted="${_EXTRACT_DIR}/llama-${RUNTIME_TAG}"
  if [[ ! -d "$extracted" ]]; then
    echo "Unexpected archive layout in ${RUNTIME_ARCHIVE}" >&2
    exit 3
  fi

  shopt -s nullglob
  so_files=("${extracted}"/*.so*)
  shopt -u nullglob
  cp -a "${extracted}/llama-server" "${extracted}/llama-cli" "${so_files[@]}" "$_STAGE_DIR/"
  chmod 0755 "${_STAGE_DIR}/llama-server" "${_STAGE_DIR}/llama-cli"
  if [[ ! -x "${_STAGE_DIR}/llama-server" || ! -x "${_STAGE_DIR}/llama-cli" ]]; then
    echo "Staged runtime binaries missing or not executable." >&2
    exit 3
  fi

  doc_tmp="$(mktemp "${DOC_DIR}/.llama-license.XXXXXX")"
  cp -a "${extracted}/LICENSE" "$doc_tmp"
  chmod 0644 "$doc_tmp"
  mv -f "$doc_tmp" "${DOC_DIR}/llama.cpp-LICENSE"

  if [[ -d "$RUNTIME_DIR" ]]; then
    _BACKUP_DIR="$(mktemp -d "$(dirname "$RUNTIME_DIR")/.ratan-ai-backup.XXXXXX")"
    rmdir "$_BACKUP_DIR"
    mv "$RUNTIME_DIR" "$_BACKUP_DIR"
  fi
  mv "$_STAGE_DIR" "$RUNTIME_DIR"
  _STAGE_DIR=""
  if [[ -n "$_BACKUP_DIR" ]]; then
    rm -rf "$_BACKUP_DIR"
    _BACKUP_DIR=""
  fi
  rm -rf "$_EXTRACT_DIR"
  _EXTRACT_DIR=""
  trap - EXIT RETURN
}

stage_model() {
  local partial partial_size attempt
  partial="${MODEL_FILE}.partial"
  mkdir -p "$MODEL_DIR"
  if verify_model; then
    write_model_sha256_atomic
    echo "Qwen3-4B model already present and verified."
    return 0
  fi

  if [[ -f "$partial" ]]; then
    partial_size="$(stat -c '%s' "$partial")"
    if (( partial_size > MODEL_SIZE )); then
      echo "Removing oversized partial model download (${partial_size} > ${MODEL_SIZE} bytes)." >&2
      rm -f "$partial"
    fi
  fi

  for attempt in 1 2; do
    if ! curl "${CURL_OPTS[@]}" --continue-at - --output "$partial" "$MODEL_URL"; then
      if [[ "$attempt" -eq 1 && -f "$partial" ]]; then
        echo "Resumed download failed; discarding partial file and retrying fresh." >&2
        rm -f "$partial"
        continue
      fi
      exit 3
    fi

    partial_size="$(stat -c '%s' "$partial")"
    if [[ "$partial_size" != "$MODEL_SIZE" ]]; then
      if [[ "$attempt" -eq 1 ]]; then
        echo "Model size mismatch (${partial_size} != ${MODEL_SIZE}); retrying fresh." >&2
        rm -f "$partial"
        continue
      fi
      echo "Model size verification failed." >&2
      rm -f "$partial"
      exit 3
    fi

    if printf '%s  %s\n' "$MODEL_SHA256" "$partial" | sha256sum --check --status; then
      break
    fi
    if [[ "$attempt" -eq 1 ]]; then
      echo "Model checksum mismatch on partial download; retrying fresh." >&2
      rm -f "$partial"
      continue
    fi
    echo "Model SHA-256 verification failed." >&2
    rm -f "$partial"
    exit 4
  done

  chmod 0644 "$partial"
  rm -f "$MODEL_FILE"
  mv -f "$partial" "$MODEL_FILE"
  write_model_sha256_atomic
}

require_command curl
require_command sha256sum
require_command tar

if verify_runtime; then
  echo "llama.cpp runtime already present."
else
  stage_runtime
fi
stage_model

echo "Verified offline AI assets are staged for the Ratan OS Lite AI Edition build."
