# Security & Isolation

GAIA does **not** sandbox itself. It runs as an ordinary process with the
privileges of the user that starts it, so the agent's `bash` tool has that
user's reach. This is deliberate: containment is a deployment decision, and the
right mechanism differs by OS and by how much you are willing to give the agent.

This document says what GAIA actually provides, and what it does not.

## Threat model

GAIA is a **single-tenant personal agent**. Its job is to read files, run
commands, and talk to you over chat. The trust envelope is the OS account it
runs as.

The realistic attack is not a remote attacker breaking into the gateway — it is
**prompt injection**: untrusted content (a Kiwix article, a fetched web page, a chat message, a file)
tells the model to do something, and the model has tools that can act. The only
thing that bounds what a successful injection can reach is the OS-level
isolation *you* put around the process.

## The one boundary: OS-level isolation (operator's choice)

Real containment comes from giving the process less reach than your normal
session — a container, a VM, a dedicated user account, or a combination. GAIA
does not pick for you; see the **Isolation** section of the README for per-OS
starting points.

Nothing inside the GAIA/Tau process is containment. Anything in-process that
screens model output operates on a string the model influences, so it is treated
here as a heuristic, never a boundary.

## What GAIA ships (friction and accident-prevention, not containment)

| Measure | What it does | What it does not do |
|---|---|---|
| **Bash gate** (`gaia/security.py`) | `bash` is refused by default in the main chat; you open it with `/bash`. `/act` and `/delegate` pre-approve bash, because invoking them is your sign-off on a plan. | Does not stop a determined model. It is a human-in-the-loop and accident control. |
| **Destructive friction tier** | Even with bash open, high-blast-radius commands (`rm -r`, `sudo`, `mkfs`, `git push --force`, `curl\|sh`) are refused once and need `/bash force`. | Regex over the raw command string; obfuscation defeats it. Not a denylist. |
| **Memory staging** | Memory writes that follow untrusted content are held until `/memory-approve`. | Not containment — it guards one durable failure (a poisoned memory that outlives the session). |
| **Secret redaction** | Environment values with credential-like names are replaced in tool output. | Best-effort; trivially defeated. Noise reduction, not a control. |
| **Kiwix URL confinement** | `kiwixsearch` contacts only the configured `kiwixUrl`; `kiwixread` only reads URLs under that server's `/content/` tree and refuses query strings, fragments, other hosts, and path traversal. | Does not sandbox `kiwix-serve` itself, and the agent still has shell access if bash is opened. |
| **GreenPT web search (opt-in)** | `websearch` uses GreenPT's free endpoint only when a stored `greenpt`/`greenpt-us` credential or `GREENPT_API_KEY` exists. GAIA's requests go to `api.greenpt.ai`; results taint the session and are redacted. | GreenPT receives the query and may fetch public pages server-side for relevance. The content is untrusted, and this is still public-web egress. |
| **Viro web fallback (opt-in)** | `webfetch` and the paid search fallback are added only when a stored `viro` credential or `VIRO_API_KEY` exists. `webfetch` rejects private, loopback, and internal targets before sending; GAIA's requests go to `api.viro.app`. Results taint the session and are redacted. | Viro search costs 1¢ and is used only after GreenPT is unavailable or empty. `webfetch` can carry data out in a public URL, the provider sees queries and URLs, and fetched content is not sandboxed. |

## External surfaces and authorization

- **Chat platforms** (Matrix, Telegram, Slack, Discord) require an allow-list and
  **fail closed** when it is empty — an empty list never means "allow everyone".
  Telegram group chats additionally require the sender on
  `allowedTelegramUserIds`.
- **Local knowledge tools** (`kiwixsearch`, `kiwixread`) contact only the
  configured `kiwix-serve` instance. Kiwix content is still untrusted input, but
  these tools provide no path to the public web.
- **GreenPT web search** (`websearch`) is present only when a GreenPT API key is
  configured. It sends queries to `api.greenpt.ai`, which may fetch public pages
  server-side for relevance. GAIA itself does not fetch an arbitrary URL through
  GreenPT.
- **Viro fallback** (`webfetch`, plus `websearch` when GreenPT is absent or
  unusable) is present only when a Viro API key is configured. It sends queries
  and URLs to `api.viro.app`, which executes the provider's own
  `web_search`/`web_fetch` server tools and refuses private, loopback, and
  internal pages. `webfetch` is still a public-web URL fetch path: a crafted
  public URL can carry data out. When both keys exist, paid Viro search is used
  only after GreenPT fails or returns no results.
- Without either key, GAIA ships no general web-search or web-fetch tool.
- The gateway **does not listen on any port**. It only makes outbound
  connections to your chat platforms, your model server, the configured Kiwix
  server, `api.greenpt.ai` when GreenPT search is enabled, and `api.viro.app`
  when the Viro fallback is enabled.

## Out of scope

- Bypasses of the in-process measures above — they are not boundaries.
- Prompt injection by itself.
- Consequences of the isolation posture you chose, or declined to choose.

## Direction

Because the largest remaining exposure is network egress and untrusted
content, GAIA's search is built local-first on an offline
[Kiwix](https://www.kiwix.org/) library. `kiwixsearch` and `kiwixread` talk
only to the operator-configured `kiwix-serve`. A GreenPT API key opts into free
public-web search for questions the local library cannot answer; a Viro key
adds `webfetch` and a 1¢ search fallback used only after GreenPT is unavailable
or empty. Without either key, the web tools are not present at all. This keeps
ordinary searches offline while letting operators deliberately opt into the
public-web egress, provider costs, and the injection/exfiltration surface that
any web fallback reintroduces.

See also: README → **Isolation** and **Local knowledge (Kiwix) with opt-in web
fallback**.
