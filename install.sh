#!/usr/bin/env bash
# install.sh — install GAIA and start its gateway.
#
# - GAIA depends on the colbymbrown/tau fork (the Python Pi-style harness); uv
#   resolves it from the git ref pinned in uv.lock — no Tau checkout needed.
# - Idempotent: re-run to update GAIA (and Tau, once the lock is re-pinned).
# - OFFERS provider API-key logins through Tau's own credential store, so cloud
#   setup does not require starting Tau and running /login first.
# - OFFERS (does not install by default) a llama.cpp router plus GGUF model
#   checkpoints for hosts with nothing else to point at; skippable with
#   GAIA_NO_LOCAL=1. Set GAIA_LLAMA_MODEL=owner/repo[:quant] to choose a
#   checkpoint non-interactively.
# - Uninstall: systemctl --user disable --now gaia-gateway llama-server
#   rm ~/.config/systemd/user/{gaia-gateway,llama-server}.service
#   rm -rf ~/.gaia && rm ~/.local/bin/{piper,whisper-cli}
#
# Usage: ./install.sh
# Env overrides: GAIA_DIR BIN_DIR GAIA_NO_LOCAL GAIA_LLAMA_MODEL
set -euo pipefail

LLAMA_VERSION=b10823 # pinned llama.cpp release; bump to update the bundled server
# whisper.cpp prebuilt bins ship only on nightly tags; b5130 is the pinned tag.
WHISPER_VERSION=b5130
# HuggingFace model files are pinned to a specific commit so installs are
# reproducible; bump the commit AND the corresponding checksum together.
PIPER_VOICES_COMMIT=1162a9173d0ce503555aed757976b7a9912eae4c
WHISPER_MODEL_COMMIT=5359861c739e955e79d9a303bcbc70fb988958b1
GAIA_DIR="${GAIA_DIR:-$HOME/GAIA}"
BIN_DIR="${BIN_DIR:-$HOME/.local/bin}"
DEFAULT_LLAMA_MODEL=unsloth/Qwen3.5-9B-GGUF:Q4_K_M

# SHA-256 of every pinned release asset (case-based lookups, not declare -A —
# macOS ships bash 3.2). A moved/changed asset fails the install.
llama_sha() {
	case "$1" in
		llama-b10823-bin-ubuntu-x64.tar.gz) echo 60bded941b372d33af43fcb2725645f3e683d8a1101e745cff00e5c3b05e58f4 ;;
		llama-b10823-bin-ubuntu-arm64.tar.gz) echo d00c11473ba50333aa93f390dd0313bedc89b1d579debf9c076007b91d0e7962 ;;
		llama-b10823-bin-ubuntu-vulkan-x64.tar.gz) echo 46720f165c1038b2cce6fbfed79370accdf74fadb0b287f9696023ae94493288 ;;
		llama-b10823-bin-ubuntu-vulkan-arm64.tar.gz) echo 0077ba29925d20501fa496ae2c02529338a9b0658bbdd1723a640b8384c0fe04 ;;
		llama-b10823-bin-macos-arm64.tar.gz) echo 4c5b7456e1cc6dc95bb550c805ddbec4831a87be1507260c742c9650648744ca ;;
		llama-b10823-bin-macos-x64.tar.gz) echo d76a9dadc80a95ac0b2ac006983ccdcb5bfdb9d585d16c70bc8d2e73cb6cb57d ;;
	esac
}
piper_sha() {
	case "$1" in
		piper_linux_x86_64.tar.gz) echo a50cb45f355b7af1f6d758c1b360717877ba0a398cc8cbe6d2a7a3a26e225992 ;;
		piper_linux_aarch64.tar.gz) echo fea0fd2d87c54dbc7078d0f878289f404bd4d6eea6e7444a77835d1537ab88eb ;;
		piper_macos_aarch64.tar.gz) echo 6b1eb03b3735946cb35216e063e7eebcc33a6bbf5dd96ec0217959bf1cdcb0cc ;;
		piper_macos_x64.tar.gz) echo ced85c0a3df13945b1e623b878a48fdc2854d5c485b4b67f62857cf551deaf8b ;;
	esac
}
whisper_sha() {
	case "$1" in
		whisper-bin-ubuntu-x64.tar.gz) echo 53e7fd8b5764edad916b8848dd0af6abb1ff1d3b86c899e79c78652412536c32 ;;
		whisper-bin-ubuntu-arm64.tar.gz) echo 93532a0e3777f26f041ffa358ee77dd88b1a33a86847c1990745327ff335a5d6 ;;
	esac
}
voice_model_sha() {
	case "$1" in
		en_US-lessac-medium.onnx) echo 5efe09e69902187827af646e1a6e9d269dee769f9877d17b16b1b46eeaaf019f ;;
		en_US-lessac-medium.onnx.json) echo efe19c417bed055f2d69908248c6ba650fa135bc868b0e6abb3da181dab690a0 ;;
	esac
}
whisper_model_sha() {
	case "$1" in
		ggml-base.en.bin) echo a03779c86df3323075f5e796cb2ce5029f00ec8869eee3fdfb897afe36c6d002 ;;
	esac
}

verify_sha256() {
	local file=$1 want=$2 label=$3 got
	[ -n "$want" ] || { echo "no pinned checksum for $label — refusing to install" >&2; exit 1; }
	if command -v sha256sum >/dev/null; then
		got=$(sha256sum "$file" | cut -d' ' -f1)
	elif command -v shasum >/dev/null; then
		got=$(shasum -a 256 "$file" | cut -d' ' -f1)
	else
		echo "missing sha256 tool (need sha256sum or shasum)" >&2; exit 1
	fi
	[ "$got" = "$want" ] || { echo "checksum mismatch for $label: expected $want, got $got" >&2; exit 1; }
	echo "checksum ok: $label"
}

need() { command -v "$1" >/dev/null || { echo "missing dependency: $1" >&2; exit 1; }; }

llama_router_base() {
	local base=${1%/}
	case "$base" in */v1) base=${base%/v1} ;; esac
	local props
	props=$(curl -s --max-time 2 "$base/props" 2>/dev/null) || return 1
	printf '%s' "$props" | grep -q '"role"[[:space:]]*:[[:space:]]*"router"' || return 1
	printf '%s\n' "$base"
}

# llama_model_field BASE NAME QUANT FIELD — read one model id or readiness state.
llama_model_field() {
	local base=$1 name=$2 quant=$3 field=$4
	curl -s --max-time 5 "$base/models" 2>/dev/null | "$GAIA_PY" -c '
import json, sys

name, quant, field = tuple(value.casefold() for value in sys.argv[1:3]) + (sys.argv[3],)
try:
    payload = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
items = payload.get("data") if isinstance(payload, dict) else payload
if not isinstance(items, list):
    raise SystemExit(1)

def matching(require_quant: bool) -> list[dict]:
    found = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            continue
        model_id = item["id"].casefold()
        if name and name not in model_id:
            continue
        if require_quant and quant and quant not in model_id:
            continue
        found.append(item)
    return found

matches = matching(require_quant=True)
if not matches and quant:
    matches = matching(require_quant=False)
if not matches:
    raise SystemExit(1)
item = matches[0]
status = item.get("status")
value = status.get("value") if isinstance(status, dict) else None
if field == "id":
    print(item["id"])
elif field == "state":
    print(value or "")
elif field == "ready":
    raise SystemExit(0 if value in {"loaded", "sleeping"} else 1)
' "$name" "$quant" "$field"
}

llama_first_model_id() {
	curl -s --max-time 5 "$1/models" 2>/dev/null | "$GAIA_PY" -c '
import json, sys
try:
    payload = json.load(sys.stdin)
except Exception:
    raise SystemExit(1)
items = payload.get("data") if isinstance(payload, dict) else payload
if not isinstance(items, list):
    raise SystemExit(1)
for item in items:
    if isinstance(item, dict) and isinstance(item.get("id"), str) and item["id"]:
        print(item["id"])
        break
'
}

# download_llama_model BASE OWNER/REPO[:QUANT] — ask the router to download and
# load one checkpoint. Sets DOWNLOADED_MODEL to the exact server-reported id.
download_llama_model() {
	local base=$1 repo=$2
	local repo_name=${repo%%:*}
	repo_name=${repo_name##*/}
	local quant=""
	case "$repo" in *:*) quant=${repo##*:} ;; esac
	case "$repo" in
		*/*) ;;
		*) echo "model must look like owner/repository[:quantization]" >&2; return 1 ;;
	esac
	case "$repo" in
		*[!A-Za-z0-9._:/-]*) echo "model contains unsupported characters: $repo" >&2; return 1 ;;
	esac

	DOWNLOADED_MODEL=$(llama_model_field "$base" "$repo_name" "$quant" id) || DOWNLOADED_MODEL=""
	if [ -n "$DOWNLOADED_MODEL" ]; then
		echo "checkpoint already present: $DOWNLOADED_MODEL"
	else
		local body code
		body=$(mktemp)
		echo "requesting server-side download of $repo (this can take a while)"
		code=$(curl -sS -o "$body" -w '%{http_code}' --max-time 30 -X POST "$base/models" \
			-H 'Content-Type: application/json' --data-binary "{\"model\":\"$repo\"}" || echo 000)
		case "$code" in
			2*|400) ;;
			*)
				echo "router rejected the download (HTTP $code): $(head -c 500 "$body")" >&2
				echo "if this repository is gated, accept its terms and give llama-server an HF_TOKEN" >&2
				rm -f "$body"
				return 1
				;;
		esac
		rm -f "$body"
	fi

	# A new model may appear immediately with status "downloading"; wait until
	# the server finishes before asking it to load the checkpoint.
	local state i
	for i in $(seq 1 7200); do
		state=$(llama_model_field "$base" "$repo_name" "$quant" state) || state=""
		case "$state" in
			downloading|"") ;;
			*) break ;;
		esac
		[ "$i" = 7200 ] && { echo "model download timed out" >&2; return 1; }
		sleep 2
	done
	if [ "$state" = "failed" ]; then
		echo "llama.cpp reported that the download failed; see journalctl --user -u llama-server" >&2
		return 1
	fi
	DOWNLOADED_MODEL=$(llama_model_field "$base" "$repo_name" "$quant" id) || DOWNLOADED_MODEL=""
	[ -n "$DOWNLOADED_MODEL" ] || { echo "download finished but the router reported no matching model id" >&2; return 1; }
	echo "checkpoint downloaded: $DOWNLOADED_MODEL"

	curl -sf -X POST "$base/models/load" -H 'Content-Type: application/json' \
		--data-binary "{\"model\":\"$DOWNLOADED_MODEL\"}" >/dev/null 2>&1 || true
	local i
	for i in $(seq 1 300); do
		if llama_model_field "$base" "$DOWNLOADED_MODEL" "" ready; then
			echo "model loaded: $DOWNLOADED_MODEL"
			return 0
		fi
		[ "$i" = 300 ] && { echo "download complete, but the model did not load (see journalctl --user -u llama-server)" >&2; return 0; }
		sleep 1
	done
	return 0
}

need git
need curl
[ -d "$GAIA_DIR" ] || { echo "GAIA not found at $GAIA_DIR (set GAIA_DIR)" >&2; exit 1; }

echo "==> 1/8 install uv (Python 3.12+ toolchain)"
if ! command -v uv >/dev/null; then
	curl -LsSf https://astral.sh/uv/install.sh | sh
	export PATH="$HOME/.local/bin:$PATH"
fi
need uv

echo "==> 2/8 sync GAIA's Python environment (Tau resolves from the pinned fork ref)"
(cd "$GAIA_DIR" && uv sync)
GAIA_PY="$GAIA_DIR/.venv/bin/python"
[ -x "$GAIA_PY" ] || { echo "uv sync did not create $GAIA_PY" >&2; exit 1; }

echo "==> 3/8 local model server and llama.cpp checkpoints (optional — offer, not default)"
# GAIA works with any OpenAI-compatible server you already run (LM Studio, Ollama,
# llama.cpp, vLLM) or a cloud provider. Installing a local llama.cpp router and
# downloading optional GGUF checkpoints is offered only so a machine with nothing
# else has a working default without opening Tau first.
setup_local_models() {
LOCAL_MODEL=""
LLAMA_ROUTER=""
if [ -n "${GAIA_NO_LOCAL:-}" ]; then
	echo "GAIA_NO_LOCAL set — skipping llama.cpp router and model download"
elif [ -x "$HOME/.gaia/agent/llama/bin/llama-server" ]; then
	LLAMA_DIR=$HOME/.gaia/agent/llama
	LLAMA_BIN=$LLAMA_DIR/bin/llama-server
	echo "llama.cpp router already installed: $LLAMA_BIN"
	if curl -s -o /dev/null -w '' --max-time 2 http://127.0.0.1:8080/health 2>/dev/null; then
		LLAMA_ROUTER=$(llama_router_base http://127.0.0.1:8080) || LLAMA_ROUTER=""
		if [ -n "$LLAMA_ROUTER" ]; then
			LOCAL_MODEL=$(llama_first_model_id "$LLAMA_ROUTER") || LOCAL_MODEL=""
			[ -n "$LOCAL_MODEL" ] && echo "router is up; available models: $LOCAL_MODEL"
		else
			echo "router is up but does not expose llama.cpp router management; use /model for its models"
		fi
	else
		echo "router is installed but not running; start it with: systemctl --user start llama-server"
	fi
else
	EXISTING=""
	for probe in "http://127.0.0.1:1234/v1" "http://127.0.0.1:11434/v1" "http://127.0.0.1:8080/v1"; do
		code=$(curl -s -o /dev/null -w '%{http_code}' --max-time 2 "$probe/models" 2>/dev/null || true)
		[ "$code" = "200" ] && { EXISTING="$probe"; break; }
	done
	if [ -n "$EXISTING" ]; then
		echo "found an existing model server at $EXISTING — GAIA will use it; no llama.cpp install needed"
		echo "  (point the config at one of its models, or pick one in chat with /model)"
		LLAMA_ROUTER=$(llama_router_base "$EXISTING") || LLAMA_ROUTER=""
		if [ -n "$LLAMA_ROUTER" ]; then
			LOCAL_MODEL=$(llama_first_model_id "$LLAMA_ROUTER") || LOCAL_MODEL=""
		fi
	else
		printf "Install a local llama.cpp router (runs on CPU, no GPU needed)? [y/N] "
		if [ -t 0 ]; then read -r -n 1 yn; echo; else yn="n"; fi
		case "$yn" in
		[yY])
			LLAMA_DIR=$HOME/.gaia/agent/llama
			LLAMA_BIN=$LLAMA_DIR/bin/llama-server
			case "$(uname -s)/$(uname -m)" in
				Linux/x86_64) plat=linux; arch=x64 ;;
				Linux/aarch64|Linux/arm64) plat=linux; arch=arm64 ;;
				Darwin/arm64) plat=darwin; arch=arm64 ;;
				Darwin/x86_64) plat=darwin; arch=x64 ;;
				*) echo "no prebuilt llama-server for $(uname -s)/$(uname -m) — install one in PATH" >&2; exit 1 ;;
			esac
			if [ "$plat" = linux ] && { command -v vulkaninfo >/dev/null || [ -d /usr/share/vulkan/icd.d ]; }; then
				variant="vulkan-$arch"
			else
				variant="$arch"
			fi
			asset="llama-${LLAMA_VERSION}-bin-${plat/linux/ubuntu}-${variant}.tar.gz"
			url="https://github.com/ggml-org/llama.cpp/releases/download/${LLAMA_VERSION}/${asset}"
			echo "downloading $url"
			tmp=$(mktemp -d)
			curl -fL "$url" -o "$tmp/a.tgz"
			verify_sha256 "$tmp/a.tgz" "$(llama_sha "$asset")" "$asset"
			mkdir -p "$tmp/x" "$LLAMA_DIR/bin"
			tar -xzf "$tmp/a.tgz" -C "$tmp/x"
			bindir=$(dirname "$(find "$tmp/x" -name llama-server -type f | head -1)")
			cp -a "$bindir/." "$LLAMA_DIR/bin/"
			chmod -R 755 "$LLAMA_DIR/bin"
			rm -rf "$tmp"

			mkdir -p "$LLAMA_DIR/models" "$HOME/.config/systemd/user"
			cat > "$HOME/.config/systemd/user/llama-server.service" <<EOF
[Unit]
Description=llama.cpp router (GAIA models)
After=network-online.target

[Service]
ExecStart=$LLAMA_BIN --host 127.0.0.1 --port 8080 --models-dir $LLAMA_DIR/models --no-models-autoload --jinja -ngl 999 -c 32768
Restart=on-failure
RestartSec=3

[Install]
WantedBy=default.target
EOF
			systemctl --user daemon-reload
			systemctl --user enable --now llama-server.service
			for i in $(seq 1 60); do
				code=$(curl -s -o /dev/null -w '%{http_code}' http://127.0.0.1:8080/health || true)
				[ "$code" = 200 ] || [ "$code" = 503 ] && break
				[ "$i" = 60 ] && { echo "llama-server did not become healthy — journalctl --user -u llama-server" >&2; exit 1; }
				sleep 1
			done
			LLAMA_ROUTER=$(llama_router_base http://127.0.0.1:8080) || LLAMA_ROUTER=""
			;;
		*)
			echo "skipped — point GAIA at your own model server or pick one in chat with /model"
			;;
		esac
	fi
fi

# Download one or more GGUF checkpoints through llama.cpp's router API. This is
# the same server-side download Tau's /local flow uses; the router owns the
# files, so GAIA never guesses Hugging Face filenames or writes model bytes.
if [ -n "${LLAMA_ROUTER:-}" ]; then
	if [ -n "${GAIA_LLAMA_MODEL:-}" ]; then
		if [ "$GAIA_LLAMA_MODEL" = "none" ]; then
			echo "GAIA_LLAMA_MODEL=none — skipping model checkpoint download"
		elif download_llama_model "$LLAMA_ROUTER" "$GAIA_LLAMA_MODEL"; then
			LOCAL_MODEL=$DOWNLOADED_MODEL
		else
			echo "warning: could not download GAIA_LLAMA_MODEL=$GAIA_LLAMA_MODEL" >&2
		fi
	elif [ -t 0 ]; then
		if [ -n "$LOCAL_MODEL" ]; then
			printf "Download another GGUF checkpoint into the router? [y/N] "
			read -r -n 1 yn; echo
			case "$yn" in [yY]*) MODEL_REPO="" ;; *) MODEL_REPO="none" ;; esac
		else
			MODEL_REPO=$DEFAULT_LLAMA_MODEL
		fi
		if [ "$MODEL_REPO" != "none" ]; then
			printf "GGUF checkpoint (owner/repo[:quant], Enter for %s, 'none' to skip): " "$MODEL_REPO"
			read -r repo
			repo=${repo:-$MODEL_REPO}
			if [ "$repo" = "none" ]; then
				echo "skipping model checkpoint download"
			elif download_llama_model "$LLAMA_ROUTER" "$repo"; then
				LOCAL_MODEL=$DOWNLOADED_MODEL
			else
				echo "warning: could not download $repo; continuing without changing the default model" >&2
			fi
		fi
	fi
fi
}
setup_local_models

echo "==> 4/8 gateway config (~/.gaia/config.toml)"
CONFIG=$HOME/.gaia/config.toml
if [ -s "$CONFIG" ]; then
	echo "config exists, keeping it"
else
	mkdir -p "$(dirname "$CONFIG")"
	printf "Chat platform — Matrix (default) or Telegram? [M/t] "
	if [ -t 0 ]; then read -r -n 1 platform; echo; else platform="m"; fi
	PLATFORM_BLOCK=""
	case "$platform" in
	[tT]*)
		while true; do
			read -r -p "Telegram bot token (from @BotFather): " TOKEN
			[ -n "$TOKEN" ] || continue
			if curl -sf "https://api.telegram.org/bot$TOKEN/getMe" | grep -q '"ok":true'; then break; fi
			echo "token invalid or Telegram unreachable — retry" >&2
		done
		DETECTED=$(curl -sf "https://api.telegram.org/bot$TOKEN/getUpdates" | grep -o '"chat":{"id":[0-9]*' | grep -o '[0-9]*' | sort -u | head -5 || true)
		[ -n "$DETECTED" ] && echo "chats seen by this bot: $(echo "$DETECTED" | tr '\n' ' ') (message the bot first if empty)"
		while true; do
			read -r -p "Your chat id to allow: " CHAT_ID
			case "$CHAT_ID" in ''|*[!0-9]*) echo "need a numeric chat id" >&2; continue;; esac
			break
		done
		PLATFORM_BLOCK="telegramBotToken = \"$TOKEN\"
allowedChatIds = [\"$CHAT_ID\"]"
		;;
	*)
		while true; do
			read -r -p "Homeserver URL (Enter for https://matrix.org): " HOMESERVER
			HOMESERVER=${HOMESERVER:-https://matrix.org}
			case "$HOMESERVER" in https://*) break;; *) echo "must start with https://" >&2;; esac
			break
		done
		while true; do
			read -r -p "Bot's full user id (e.g. @gaia-bot:matrix.org): " USER_ID
			case "$USER_ID" in @*:*) break;; *) echo "must look like @name:server" >&2; continue;; esac
		done
		while true; do
			read -r -p "Bot's access token (Element → Settings → Help & About → Access Token, logged in as the bot): " MTOKEN
			[ -n "$MTOKEN" ] || { echo "token required" >&2; continue; }
			break
		done
		read -r -p "Room id to allow (Element → room settings → Advanced → Internal room ID): " ROOM_ID
		PLATFORM_BLOCK="matrixHomeserver = \"$HOMESERVER\"
matrixUserId = \"$USER_ID\"
matrixAccessToken = \"$MTOKEN\"
allowedMatrixRoomIds = [\"$ROOM_ID\"]"
		;;
	esac
	MODEL_BLOCK=""
	if [ -n "$LOCAL_MODEL" ]; then
		MODEL_BLOCK="

[model]
provider = \"llama.cpp\"
id = \"$LOCAL_MODEL\""
	fi
	cat > "$CONFIG" <<EOF
$PLATFORM_BLOCK$MODEL_BLOCK
EOF
	chmod 600 "$CONFIG"
	if [ -n "$LOCAL_MODEL" ]; then
		echo "wrote $CONFIG (model ids on the router: curl http://127.0.0.1:8080/models)"
	else
		echo "wrote $CONFIG (no default model — run /model in chat to pick one)"
	fi
fi

echo "==> 5/8 local voice (optional: piper TTS, whisper.cpp STT)"
if [ ! -s "$CONFIG" ]; then
	echo "no config — skipping voice setup"
else
	printf "Install local voice (piper + whisper.cpp + models, ~250 MB)? [y/N] "
	if [ -t 0 ]; then read -r -n 1 yn; echo; else yn="n"; fi
	case "$yn" in
	[yY])
		command -v ffmpeg >/dev/null || echo "hint: ffmpeg missing — voice needs it (sudo apt install ffmpeg / brew install ffmpeg)" >&2
		if command -v piper >/dev/null; then
			echo "piper: already installed ($(command -v piper))"
		else
			case "$(uname -s)/$(uname -m)" in
				Linux/x86_64) piper_tgz=piper_linux_x86_64.tar.gz ;;
				Linux/aarch64) piper_tgz=piper_linux_aarch64.tar.gz ;;
				Darwin/arm64) piper_tgz=piper_macos_aarch64.tar.gz ;;
				Darwin/x86_64) piper_tgz=piper_macos_x64.tar.gz ;;
				*) piper_tgz="" ;;
			esac
			if [ -z "$piper_tgz" ]; then
				echo "no prebuilt piper for $(uname -s)/$(uname -m) — install it on PATH manually" >&2
			else
				tmp=$(mktemp -d)
				curl -fL "https://github.com/rhasspy/piper/releases/download/2023.11.14-2/$piper_tgz" -o "$tmp/p.tgz"
				verify_sha256 "$tmp/p.tgz" "$(piper_sha "$piper_tgz")" "$piper_tgz"
				mkdir -p "$tmp/x" "$HOME/.gaia/piper"
				tar -xzf "$tmp/p.tgz" -C "$tmp/x"
				cp -a "$tmp/x/piper/." "$HOME/.gaia/piper/"
				ln -sf "$HOME/.gaia/piper/piper" "$BIN_DIR/piper"
				rm -rf "$tmp"
				echo "piper installed: $HOME/.gaia/piper/piper (symlinked as $BIN_DIR/piper)"
			fi
		fi

		mkdir -p "$HOME/.gaia/voices"
		if [ -s "$HOME/.gaia/voices/en_US-lessac-medium.onnx" ]; then
			echo "piper voice: already downloaded"
		else
			echo "downloading en_US-lessac-medium voice (~63 MB)"
			vbase=https://huggingface.co/rhasspy/piper-voices/resolve/${PIPER_VOICES_COMMIT}/en/en_US/lessac/medium
			tmpv=$(mktemp -d)
			curl -fL "$vbase/en_US-lessac-medium.onnx" -o "$tmpv/en_US-lessac-medium.onnx"
			verify_sha256 "$tmpv/en_US-lessac-medium.onnx" "$(voice_model_sha en_US-lessac-medium.onnx)" "en_US-lessac-medium.onnx"
			curl -fL "$vbase/en_US-lessac-medium.onnx.json" -o "$tmpv/en_US-lessac-medium.onnx.json"
			verify_sha256 "$tmpv/en_US-lessac-medium.onnx.json" "$(voice_model_sha en_US-lessac-medium.onnx.json)" "en_US-lessac-medium.onnx.json"
			cp "$tmpv/en_US-lessac-medium.onnx" "$HOME/.gaia/voices/en_US-lessac-medium.onnx"
			cp "$tmpv/en_US-lessac-medium.onnx.json" "$HOME/.gaia/voices/en_US-lessac-medium.onnx.json"
			rm -rf "$tmpv"
		fi
		PIPER_VOICE=$HOME/.gaia/voices/en_US-lessac-medium.onnx

		if [ -x "$HOME/.gaia/whisper/whisper-cli" ]; then
			# Re-link on every run: an older gateway install may have left a stale
			# wrapper (e.g. pointing at ~/.pi-gateway) that exits 127.
			ln -sf "$HOME/.gaia/whisper/whisper-cli" "$BIN_DIR/whisper-cli"
			echo "whisper: already installed (relinked $BIN_DIR/whisper-cli)"
		elif command -v whisper-cli >/dev/null || command -v whisper >/dev/null; then
			echo "whisper: already installed ($(command -v whisper-cli || command -v whisper))"
		else
			case "$(uname -s)/$(uname -m)" in
				Linux/x86_64) wb=whisper-bin-ubuntu-x64.tar.gz ;;
				Linux/aarch64) wb=whisper-bin-ubuntu-arm64.tar.gz ;;
				*) wb="" ;;
			esac
			if [ -z "$wb" ]; then
				echo "no prebuilt whisper.cpp for $(uname -s)/$(uname -m) — install manually (e.g. brew install whisper-cpp)" >&2
			else
				tmp=$(mktemp -d)
				curl -fL "https://github.com/ggml-org/whisper.cpp/releases/download/${WHISPER_VERSION}/$wb" -o "$tmp/w.tgz"
				verify_sha256 "$tmp/w.tgz" "$(whisper_sha "$wb")" "$wb"
				mkdir -p "$tmp/x" "$HOME/.gaia/whisper"
				tar -xzf "$tmp/w.tgz" -C "$tmp/x"
				wbin=$(find "$tmp/x" -type f \( -name whisper-cli -o -name whisper -o -name main \) | head -1)
				[ -n "$wbin" ] || { echo "whisper archive contained no binary" >&2; exit 1; }
				cp -a "$tmp/x/." "$HOME/.gaia/whisper/"
				chmod +x "$HOME/.gaia/whisper/$(basename "$wbin")"
				ln -sf "$HOME/.gaia/whisper/$(basename "$wbin")" "$BIN_DIR/whisper-cli"
				rm -rf "$tmp"
				echo "whisper installed: $wbin (symlinked as $BIN_DIR/whisper-cli)"
			fi
		fi

		if [ -s "$HOME/.gaia/whisper/ggml-base.en.bin" ]; then
			echo "whisper model: already downloaded"
		else
			echo "downloading ggml-base.en (~148 MB)"
			tmpw=$(mktemp -d)
			curl -fL "https://huggingface.co/ggerganov/whisper.cpp/resolve/${WHISPER_MODEL_COMMIT}/ggml-base.en.bin" \
				-o "$tmpw/ggml-base.en.bin"
			verify_sha256 "$tmpw/ggml-base.en.bin" "$(whisper_model_sha ggml-base.en.bin)" "ggml-base.en.bin"
			cp "$tmpw/ggml-base.en.bin" "$HOME/.gaia/whisper/ggml-base.en.bin"
			rm -rf "$tmpw"
		fi
		WHISPER_MODEL=$HOME/.gaia/whisper/ggml-base.en.bin

		"$GAIA_PY" - "$PIPER_VOICE" "$WHISPER_MODEL" <<'PY'
import sys
from gaia.config import update_config_file
piper_voice, whisper_model = sys.argv[1:3]
def _set_voice(cfg: dict) -> None:
    cfg["piperVoice"] = piper_voice
    cfg["whisperModel"] = whisper_model
update_config_file(_set_voice)
PY
		echo "voice enabled in $CONFIG"
		;;
	*) echo "skipped — voice stays disabled (no piperVoice/whisperModel in config)" ;;
	esac
fi

echo "==> 6/8 provider setup (optional — credentials stay in ~/.gaia/agent)"
if [ -t 0 ]; then
	setup_status=0
	(cd "$GAIA_DIR" && "$GAIA_PY" -m gaia.setup) || setup_status=$?
	case "$setup_status" in
	0) ;;
	10)
		setup_local_models
		if [ -n "$LOCAL_MODEL" ]; then
			(cd "$GAIA_DIR" && "$GAIA_PY" -c 'import sys; from gaia.setup import save_local_model; save_local_model(sys.argv[1]); print(f"GAIA default model: llama.cpp/{sys.argv[1]}")' "$LOCAL_MODEL")
		else
			echo "warning: local model download did not complete; default model unchanged" >&2
		fi
		;;
	*) echo "warning: provider setup did not complete; you can run it again with ./install.sh" >&2 ;;
	esac
else
	echo "non-interactive install — skipping provider login"
	echo "  set the provider's API-key environment variable, or re-run ./install.sh in a terminal"
fi

echo "==> 7/8 install systemd user service (autostart + restart on crash)"
need systemctl
mkdir -p "$HOME/.config/systemd/user"
sed "s|@GAIA_DIR@|$GAIA_DIR|; s|@BIN_DIR@|$BIN_DIR|" "$GAIA_DIR/gaia-gateway.service" \
	> "$HOME/.config/systemd/user/gaia-gateway.service"
systemctl --user daemon-reload
systemctl --user enable --now gaia-gateway.service
loginctl enable-linger "$USER" 2>/dev/null \
	|| echo "note: enable-linger needs polkit/root — run 'sudo loginctl enable-linger $USER' once" >&2

echo "==> 8/8 verify"
(cd "$GAIA_DIR" && uv run python -c "import gaia, tau_coding; print('GAIA', gaia.__version__, 'on Tau', tau_coding.__version__)")

echo "==> done"
echo "GAIA now runs on the Tau fork and as a service:"
echo "  systemctl --user status gaia-gateway     # state"
echo "  journalctl --user -u gaia-gateway -f     # logs"
if [ -n "$LOCAL_MODEL" ]; then
	echo "local model: llama.cpp router on http://127.0.0.1:8080 (curl http://127.0.0.1:8080/models for ids)"
else
	echo "no local model server installed — pick a model in chat with /model (any OpenAI-compatible"
	echo "endpoint or cloud provider works; see README \"Choose a model\")"
fi
echo "Tau config, provider credentials, and model preferences live in ~/.gaia/agent; re-run"
echo "./install.sh to add a provider login or another GGUF checkpoint. The agent's working root is"
echo "~/gaia-workspace"
echo "(set \"workspace\" in ~/.gaia/config.toml to change it). GAIA does not sandbox itself — for"
echo "containment, run the whole process in a container, VM, or dedicated user account (docs/security.md)."
