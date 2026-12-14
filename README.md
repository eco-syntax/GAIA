# GAIA (Green AI Assistant)

GAIA is a context-disciplined, local-first agent gateway built on [Tau](https://github.com/colbymbrown/tau)—a Python fork of the [Pi](https://github.com/earendil-works/pi)-style minimalist coding-agent harness, optimized for high-performance, eco-friendly local LLM inference.

While most agents are designed for massive cloud-based context windows, GAIA is engineered for the reality of local models: **frugality is a feature, not a limitation.**

---

## 🌿 The Philosophy: Frugal Intelligence

Every token used is energy consumed. GAIA prioritizes:
- **Minimal Context Waste**: Strategies to prevent long conversations from bloating local model context windows.
- **Local-First Inference**: Built-in support for LM Studio, Ollama, llama.cpp, and vLLM.
- **Identity-Linked Memory**: Durable, searchable, and scoped memory that follows you across platforms.
- **Operator-Controlled Isolation**: GAIA does not sandbox itself. It runs as you, and it tells you honestly how to contain the whole process (see [Isolation](#-isolation-recommended--you-choose)). It does not dress an in-process filter up as a security boundary.

---

## 🚀 Core Pillars

### 1. Context Discipline (The Workflow)
To prevent "context exhaustion" in local models, GAIA implements a three-stage workflow:
- **`/plan` (Exploration)**: A read-only mode for browsing code, searching the local Kiwix library (with the optional public-web fallback), and discussing approach. The model's goal is to produce a decision-complete markdown plan.
- **`/act` (Implementation)**: A single-session implementation mode where the agent executes the plan. Invoking `/act` acts as a continuous approval for bash commands.
- **`/delegate <file>` (Execution)**: The "frugal-context escape hatch." GAIA spawns a **fresh, headless session** seeded *only* with your plan. This ensures the implementation phase has maximum available context, unburdened by the long history of the planning conversation.

### 2. Security & Isolation
GAIA treats every tool response (Kiwix, shell, files) as untrusted data.
- **No self-sandboxing**: the gateway runs with your user's privileges. Containment is your decision — see [Isolation](#-isolation-recommended--you-choose).
- **The Bash Gate**: shell access is **deny-by-default** in the main chat. You open it with `/bash`. `/act` and `/delegate` pre-approve bash, because invoking them is your sign-off on a plan.
- **Honest about what the controls are**: the bash gate and output redaction are friction and accident-prevention, not containment. The full picture is in [`docs/security.md`](docs/security.md).

### 3. Identity-Linked Memory & Recall
- **Identity Bridging**: Use `/link` to connect your Telegram, Slack, Discord, or Matrix accounts.
- **Unified Memory**: Linked identities share a single, durable `MEMORY.md`.
- **FTS5 Recall**: The `recall` tool provides high-speed, full-text search over all historical session logs, providing a one-shot summary of relevant past context.

---

## 🛠 Command Reference

| Command | Description |
|:---|:---|
| `/new` | Start a fresh session. |
| `/model` | Pick a provider and model (local or eco-friendly cloud). |
| `/plan` | Enter read-only planning mode. |
| `/act` | Enter implementation mode (approves bash). |
| `/delegate <file>`| Run a plan in a fresh, zero-history session (bash approved). |
| `/link [code]` | Bridge identity to another platform. |
| `/bash` | Enable/disable the bash tool for this session. |
| `/bash force` | One-shot bypass for high-impact commands. |
| `/status` | Check model and bash gate state. |
| `/stop` | Interrupt a running turn. |

---

## ⚡ Quick Start

### Linux (recommended path)

```bash
git clone https://github.com/eco-syntax/GAIA.git ~/GAIA
cd ~/GAIA
./install.sh
```

`install.sh` installs `uv`, builds the virtualenv with the pinned Tau fork (resolved from `uv.lock` — no Tau checkout needed), and writes `~/.gaia/config.toml` — prompting for your chat platform (Matrix by default, Telegram as an alternative). Run it to set up a featured cloud provider (GreenPT, Viro AI, and any providers later marked `featured` in Tau), a custom OpenAI-compatible server, or a bundled llama.cpp model. Provider credentials always go to GAIA's `~/.gaia/agent/credentials.json`; **do not use standalone Tau `/login`**, which writes to the separate `~/.tau` state directory. It then installs a systemd **user service** so the gateway starts on login and restarts on crash.

It does **not** require a model server, but if the machine has nothing else it *offers* to install a llama.cpp router and download a GGUF checkpoint — the CPU-friendly [Qwen3.5-9B](https://huggingface.co/unsloth/Qwen3.5-9B-GGUF) by default, or any `owner/repository[:quantization]` you enter. If it detects LM Studio, Ollama, or a llama.cpp router already running, it uses that instead and can still download extra checkpoints through the router. You can also choose the bundled llama.cpp option during provider setup. Set `GAIA_NO_LOCAL=1` to skip local model setup entirely, or `GAIA_LLAMA_MODEL=owner/repo[:quant]` (or `none`) to choose the checkpoint non-interactively.

Once it is up, message the bot in the chat you allow-listed and send `/status`. Model not right? Pick one any time in chat with `/model`.

```bash
systemctl --user status gaia-gateway     # service state
journalctl --user -u gaia-gateway -f     # logs
```

### Manual install (any OS with Python 3.12+ and [uv](https://docs.astral.sh/uv/))

```bash
git clone https://github.com/eco-syntax/GAIA.git ~/GAIA
cd ~/GAIA && uv sync
```

`uv sync` installs GAIA together with the Tau fork commit pinned in `uv.lock`. To work on Tau itself, point GAIA's venv at a live, editable Tau checkout instead:

```bash
git clone https://github.com/colbymbrown/tau.git ~/tau
cd ~/GAIA && uv pip install -e ../tau   # reverts on the next `uv sync`
```

Write `~/.gaia/config.toml` with at least one platform and a non-empty allow-list (see [Configuration](#️-configuration)), then:

```bash
.venv/bin/python -m gaia
```

On **Windows or macOS**, run this under WSL2 or inside a container/VM rather than natively — see [Isolation](#-isolation-recommended--you-choose). macOS has no `systemd`, so there is no service manager to install.

### Choose a model

Pick or switch the model any time in chat with `/model`, or set `[model]` in `~/.gaia/config.toml`:

- **Bundled llama.cpp** (Linux installer):
  ```toml
  [model]
  provider = "llama.cpp"
  id = "Qwen3.5-9B-Q4_K_M"
  ```
- **A cloud provider login**: `install.sh` stores an API key for a featured provider and can set its default model as GAIA's. Always rerun `./install.sh` to add logins; standalone Tau uses a different state directory.
- **A server you already run** (LM Studio, Ollama, vLLM, …): set `provider` and `id` under `[model]` in `~/.gaia/config.toml` (or pick via `/model`), and set the base URL env var if it is not on the provider's default port (`LM_STUDIO_BASE_URL`, `OLLAMA_BASE_URL`, `LLAMA_BASE_URL`, …).
- **Anything OpenAI-compatible**: choose **Custom OpenAI-compatible server** in `install.sh` and enter its base URL, model id, and optional API key. GAIA saves it as the `custom` provider in `~/.gaia/agent/catalog.toml`; rerunning setup replaces that one custom entry.

---

### Local knowledge (Kiwix) with opt-in web fallback

GAIA's search is local-first. It talks to a local
[`kiwix-serve`](https://www.kiwix.org/) instance and has no general web tools
by default.

Download one or more ZIM files from the [Kiwix library](https://library.kiwix.org/), then serve them locally:

```bash
kiwix-serve --port=8090 /path/to/your/*.zim
```

Point GAIA at it in `~/.gaia/config.toml`:

```toml
kiwixUrl = "http://127.0.0.1:8090"
# Optional: restrict searches to specific ZIM books.
# kiwixBooks = ["wikipedia_en_all_maxi_2026-01"]
# Optional: required when your library mixes languages.
# Use the ISO 639-3 code from the ZIM metadata, for example "eng".
# kiwixLanguage = "eng"
```

`KIWIX_URL` overrides `kiwixUrl`. If `kiwixBooks` and `kiwixLanguage` are both
unset, GAIA searches all books in the library; Kiwix requires those books to
share one language. Keep `kiwix-serve` bound to loopback or your private LAN.

#### Optional public-web fallback (GreenPT free, then Viro)

A **GreenPT API key** enables `websearch` through GreenPT's free
[web-search endpoint](https://docs.greenpt.ai/websearch). A **Viro AI API key**
adds `webfetch` (via Viro's free
[`viro:web_fetch` server tool](https://console.viro.app/docs/tools)) and acts as
the paid search fallback (`viro:web_search`, 1¢ per search). The agent is
instructed to try Kiwix first and only fall back when the local library has no
useful coverage or is unavailable.

When both keys exist, `websearch` uses GreenPT first and calls Viro's paid
search only if GreenPT fails or returns no results. With only a Viro key,
`websearch` uses Viro directly; with only a GreenPT key, `websearch` is available
but `webfetch` is not, though GreenPT may return relevance-filtered
`relevant_content` for the top results. Install stores these keys under
`greenpt` (or the regional `greenpt-us`)/`viro`; `GREENPT_API_KEY` and
`VIRO_API_KEY` also work. Without either key, no web tool is added to the
session.

Either key is an explicit opt-in to public-web egress. GreenPT search is free;
Viro search costs 1¢ (billed separately); Viro fetch is free, but fetched content
adds input tokens. GreenPT's search pipeline may scrape public result pages
server-side; Viro's fetch endpoint rejects private, loopback, and internal
addresses. The Viro helper uses `viro/deepseek-v4-pro` by default; set
`VIRO_WEB_MODEL` to use another model.

---

## 🔒 Isolation (recommended — you choose)

GAIA does not ship a container or a sandbox, because the right mechanism depends on your OS, your threat model, and how much you trust the content the agent reads. Treat the gateway like any other process that can run shell commands as you, and give it the isolation you would give a script you don't fully trust.

The gateway needs: outbound access to your chat platforms, your model server, the configured `kiwix-serve` instance, and — only when a GreenPT or Viro key is configured — `api.greenpt.ai` and/or `api.viro.app` for the web fallback; read/write access to its workspace (default `~/gaia-workspace`) and its state directory (`~/.gaia`). It does **not** listen on any port.

### Linux

You have the most options here:

- **Dedicated user account.** Create an unprivileged user and run the gateway as that user, so the agent cannot reach your personal files. This is the cheapest meaningful separation.
- **systemd hardening.** Now that the gateway no longer nests its own sandbox, systemd's mount-namespace directives work. A drop-in such as `~/.config/systemd/user/gaia-gateway.service.d/hardening.conf` can set `ProtectSystem=strict`, `ProtectHome=read-only`, `PrivateTmp=yes`, `NoNewPrivileges=yes`, and `ReadWritePaths=%h/.gaia %h/gaia-workspace`. Note: some distros' *user* managers reject mount-namespace directives (e.g. Ubuntu's AppArmor user-namespace restriction); if `daemon-reload` complains, use a system service or a container instead.
- **Container.** Run it in Podman or Docker — build a Python image (or use `python:3.12-slim`), install GAIA/Tau inside, mount *only* the workspace and state directories, and run `python -m gaia`. `podman` rootless is a good default.
- **VM or `firejail`/`bubblewrap`.** A full VM (or a hand-rolled `bubblewrap`/`firejail` wrapper) if you want isolation stronger than namespaces but lighter than a machine.

### Windows

- **WSL2 (Ubuntu) with systemd enabled** is the closest thing to the Linux path; follow the Linux guidance inside it.
- **A Linux container** via Docker Desktop or Podman Desktop.
- **Windows Sandbox or a Hyper-V VM** for whole-process isolation.
- Running GAIA natively on Windows is not supported — the toolchain targets POSIX.

### macOS

- **A Linux container** via Docker Desktop, Colima, or `podman machine`.
- **A Linux VM** (UTM, Parallels, VMware) if you want stronger separation than a container.
- Running natively is possible (`./.venv/bin/python -m gaia`), but it runs with your full user privileges — do that only if you accept that.

### In all cases

- Expose only the workspace and `~/.gaia` to the process.
- Restrict egress where you can. The agent has no legitimate reason to reach anything except your chat platforms, your model server, the local Kiwix server, and (if you configure GreenPT/Viro keys) those providers' APIs for the web fallback. Without those keys, GAIA's search tools contact no public web host.
- Remember the bash gate is friction, not a boundary. It slows the agent down; it does not contain it.

---

## ⚙️ Configuration

### `~/.gaia/config.toml`

Platform tokens, allow-lists, the default model, the workspace, and voice settings all live in `~/.gaia/config.toml`. `install.sh` generates it interactively; you can also edit it by hand (keep it `chmod 600`).

```toml
matrixHomeserver = "https://matrix.org"
matrixUserId = "@gaia-bot:matrix.org"
matrixAccessToken = "…"
allowedMatrixRoomIds = ["!aBcDeFgHiJkLmNoP:matrix.org"]
workspace = "/home/you/gaia-workspace"

[model]
provider = "llama.cpp"
id = "Qwen3.5-9B-Q4_K_M"
```

Supported platform keys:
- **Matrix**: `matrixHomeserver`, `matrixUserId`, `matrixAccessToken`, `allowedMatrixRoomIds`
- **Telegram**: `telegramBotToken`, `allowedChatIds`, and (for group chats) `allowedTelegramUserIds`
- **Slack**: `slackBotToken`, `slackAppToken`, `allowedSlackChatIds`
- **Discord**: `discordBotToken`, `allowedDiscordChatIds`

Every enabled platform requires a **non-empty allow-list** — GAIA refuses to start otherwise, so an empty list can never mean "allow everyone". Optional model routing tables: `[planModel]` for `/plan`, `[actModel]` for `/act` and `/delegate`.

### Providers and models (`~/.gaia/agent/`)

Model routing is owned by Tau. `/model` reads and writes `~/.gaia/config.toml` and Tau's provider settings under `~/.gaia/agent/`, and any custom OpenAI-compatible provider you register in `~/.gaia/agent/catalog.toml` shows up in `/model` automatically. `/model` lists featured built-in providers GAIA can actually call (saved credential or `*_API_KEY` environment variable), plus configured custom providers and keyless local aliases selected in `config.toml`. Provider API keys saved by `install.sh` live in `~/.gaia/agent/credentials.json`; provider preferences and the durable default model live alongside them in `~/.gaia/agent/providers.json`. Rerun `./install.sh` to add a provider login or configure another custom/local model; it owns this setup flow.

---

## 📖 Technical Architecture

GAIA is built on the **Tau** engine, which provides:
- **Context-Aware Tooling**: GAIA's `read`, `edit`, and `write` handling keeps file access rooted at the workspace and treats every tool result as untrusted data.
- **Local Knowledge Tools**: `kiwixsearch` and `kiwixread` search a local `kiwix-serve` library, cap article text to prevent context flooding, and save longer articles to disk. A GreenPT key enables free `websearch`; a Viro AI key adds `webfetch` and a paid search fallback.
- **Memory Staging**: Memory updates from untrusted sources (Kiwix, web pages, command output) are staged for user approval via `/memory-approve`.

GAIA's Python package lives in `gaia/`; the gateway drives one Tau `CodingSession` per chat, with GAIA's own tool set (local Kiwix, optional GreenPT/Viro web fallback, memory, gated bash, schedules, attachments, plan writing). It makes outbound connections only and binds no ports.

See [`docs/security.md`](docs/security.md) for the threat model and what each in-process control does and does not do.
