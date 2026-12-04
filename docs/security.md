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
**prompt injection**: untrusted content (a web page, a chat message, a file)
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
| **`fetchpage` origin guard** | `fetchpage` only fetches bare site origins, so a page cannot smuggle data out in a path, query, or fragment. | Does not stop other egress. |

## External surfaces and authorization

- **Chat platforms** (Matrix, Telegram, Slack, Discord) require an allow-list and
  **fail closed** when it is empty — an empty list never means "allow everyone".
  Telegram group chats additionally require the sender on
  `allowedTelegramUserIds`.
- **Web tools** (`websearch`, `fetchpage`) are both the untrusted-content intake
  *and* the network egress surface. Enabling them adds a prompt-injection path
  and an exfiltration path. Disabling them — or replacing them with a local
  knowledge source — removes more attack surface than any in-process control.
- The gateway **does not listen on any port**. It only makes outbound
  connections to your chat platforms, your model server, and (if enabled) the
  web tools.

## Out of scope

- Bypasses of the in-process measures above — they are not boundaries.
- Prompt injection by itself.
- Consequences of the isolation posture you chose, or declined to choose.

## Direction

Because the largest remaining exposure is network egress and untrusted web
content, the intended local-first direction is to replace `websearch`/`fetchpage`
with an offline knowledge source (for example [Kiwix](https://www.kiwix.org/)),
leaving the chat channels as the only external interface. That removes the
injection and exfiltration surface instead of trying to filter it.

See also: README → **Isolation**.
