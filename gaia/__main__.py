"""GAIA gateway entry point.

Ported from the original TypeScript gateway: start every configured chat
transport, and run each chat's turns through a Tau coding session.
"""

from __future__ import annotations

import asyncio
import os
import re
import signal
import sys
from pathlib import Path

from .agent import ChatSessions, run_delegate, turn_outcome
from .attachments import save_attachment
from .config import Config, load_config, workspace_dir
from .format import to_spoken_text
from .identity import consume_link, create_pending_link, whoami
from .memory import (
    approve_staged_memory,
    drop_staged_memory,
    load_memory,
    memory_file_for_chat,
    pending_memory_staged,
    take_pending_memory_update,
)
from .net import deepest_cause, error_code, sleep
from .plan import ACT_PROMPT, MODE_ENDED, PLAN_PROMPT
from .platform import CallbackPress, ChatMessage, ChatRef, InlineButton, Platform, chat_key
from .schedule_store import list_schedules, load_schedules
from .schedules import start_scheduler
from .security import bash_gate
from .stt import stt_available, transcribe
from .tts import synthesize, tts_available

TOOL_ICONS = {
    "kiwixsearch": "📚",
    "kiwixread": "📖",
    "websearch": "🌐",
    "webfetch": "🔗",
    "bash": "⚙️",
    "read": "📄",
    "schedule": "🔁",
}
MODELS_PER_PAGE = 10
STALL_ERROR = re.compile(r"stalled|no data received|timed?.?out|timeout|connection.?(lost|reset|closed)", re.IGNORECASE)


def _describe_error(err: BaseException) -> str:
    deep = deepest_cause(err)
    message = str(deep) if str(deep) else str(err)
    code = error_code(err)
    return f"{message} ({code})" if code else message


class Gateway:
    def __init__(self, config: Config, workspace: Path) -> None:
        self.config = config
        self.workspace = workspace
        self.chats = ChatSessions(config)
        self.platforms: dict[str, Platform] = {}
        self.stop = asyncio.Event()
        self.chains: dict[str, asyncio.Task] = {}
        self.active_turns: dict[str, object] = {}
        self.scheduler = None
        self.use_tts = bool(config.piperVoice) and tts_available(config.piperVoice)
        self.use_stt = bool(config.whisperModel) and stt_available(config.whisperModel)
        self._poll_tasks: list[asyncio.Task] = []

    # -- setup ---------------------------------------------------------------
    def build_platforms(self) -> None:
        from .platforms.discord import create_discord_platform
        from .platforms.matrix import create_matrix_platform
        from .platforms.slack import create_slack_platform
        from .platforms.telegram import create_telegram_platform

        cfg = self.config
        if cfg.telegramBotToken:
            self.platforms["telegram"] = create_telegram_platform(
                cfg.telegramBotToken, cfg.allowedChatIds, cfg.allowedTelegramUserIds
            )
            group_ids = [cid for cid in cfg.allowedChatIds if cid.startswith("-")]
            if group_ids and not cfg.allowedTelegramUserIds:
                print(
                    f"Telegram: group chat(s) {', '.join(group_ids)} are allow-listed but "
                    "allowedTelegramUserIds is empty — group messages are IGNORED (fail-closed)."
                )
        if cfg.slackBotToken and cfg.slackAppToken:
            self.platforms["slack"] = create_slack_platform(
                cfg.slackBotToken, cfg.slackAppToken, cfg.allowedSlackChatIds
            )
        if cfg.discordBotToken:
            self.platforms["discord"] = create_discord_platform(cfg.discordBotToken, cfg.allowedDiscordChatIds)
        if cfg.matrixAccessToken and cfg.matrixHomeserver and cfg.matrixUserId:
            self.platforms["matrix"] = create_matrix_platform(
                cfg.matrixHomeserver, cfg.matrixUserId, cfg.matrixAccessToken, cfg.allowedMatrixRoomIds
            )

    async def start(self) -> None:
        self.build_platforms()
        if self.config.piperVoice and not self.use_tts:
            print("piper not found or voice model missing; voice replies disabled")
        if self.config.whisperModel and not self.use_stt:
            print("whisper.cpp not found or model missing; voice messages ignored")

        load_schedules()
        self.scheduler = start_scheduler(
            self.config,
            lambda ref, text: self.deliver(ref, text),
            self._inject_context,
        )
        for platform in self.platforms.values():
            await platform.verify()

        from .platforms.telegram import set_my_commands

        if "telegram" in self.platforms:
            asyncio.ensure_future(
                set_my_commands(
                    self.config.telegramBotToken,
                    [
                        {"command": "new", "description": "Start a fresh session"},
                        {"command": "plan", "description": "Toggle plan mode (read-only planning + write_plan)"},
                        {"command": "act", "description": "Implement the plan in this session (bash approved)"},
                        {"command": "done", "description": "Exit plan/act mode, re-lock bash"},
                        {"command": "delegate", "description": "Implement a plan file in a fresh session"},
                        {"command": "link", "description": "Link this chat to another chat's identity"},
                        {"command": "whoami", "description": "Show the linked identity"},
                        {"command": "status", "description": "Show model and bash state"},
                        {"command": "stop", "description": "Interrupt the current turn"},
                        {"command": "model", "description": "Show or switch the model"},
                        {"command": "refresh", "description": "Reload provider catalogs"},
                        {"command": "restart", "description": "Restart the gateway service"},
                        {"command": "bash", "description": "Approve or lock bash"},
                    ],
                )
            )
        state_path = Path(os.environ.get("GAIA_STATE") or Path.home() / ".gaia")
        print(
            f"gaia-gateway running (state: {state_path}), "
            f"platforms: {', '.join(self.platforms)}, {len(list_schedules())} schedules)"
        )
        for platform in self.platforms.values():
            task = asyncio.ensure_future(self._poll_loop(platform))
            self._poll_tasks.append(task)
        await self.stop.wait()
        await self._shutdown()

    async def _shutdown(self) -> None:
        if self.scheduler is not None:
            await self.scheduler.stop()
        for task in self._poll_tasks:
            task.cancel()
        for session in list(self.chats._sessions.values()):
            try:
                await session.aclose()
            except Exception:  # noqa: BLE001
                pass

    async def _poll_loop(self, platform: Platform) -> None:
        try:
            async for message in platform.poll(self.stop):
                await self.on_message(message)
        except asyncio.CancelledError:
            raise
        except Exception as err:  # noqa: BLE001
            if self.stop.is_set():
                return
            print(f"{platform.id} poll loop failed: {err}")

    # -- delivery ------------------------------------------------------------
    async def deliver(self, ref: ChatRef, text: str, voice: bool = False) -> None:
        platform = self.platforms.get(ref.platform)
        if platform is None:
            return
        if voice and self.use_tts and self.config.piperVoice and platform.supports_voice:
            try:
                data, mime = await synthesize(to_spoken_text(text), self.config.piperVoice)
                if mime == "audio/ogg":
                    await platform.send_voice(ref, data, mime)
                    return
            except Exception as err:  # noqa: BLE001
                print(f"tts failed, sending text: {err}")
        await platform.send_text(ref, text)

    async def _report_turn_error(self, ref: ChatRef, err: BaseException) -> None:
        """Best-effort: tell the chat an enqueued turn failed, so it is never silent."""
        try:
            await self.deliver(ref, f"Error: request failed — {_describe_error(err)}. Please resend.")
        except Exception:  # noqa: BLE001
            pass

    async def _inject_context(self, ref: ChatRef, content: str) -> None:
        session = await self.chats.get(ref)
        session.queue_steering_message(content, custom_type="scheduled_task")

    # -- per-chat serialization ---------------------------------------------
    def _enqueue(self, chat_id: str, task, on_error=None) -> None:
        async def runner() -> None:
            try:
                await task()
            except Exception as err:  # noqa: BLE001
                print("turn failed:", err)
                if on_error is not None:
                    try:
                        await on_error(err)
                    except Exception:  # noqa: BLE001
                        pass

        previous = self.chains.get(chat_id)
        if previous is not None and not previous.done():

            async def chained() -> None:
                try:
                    await previous
                except Exception:  # noqa: BLE001
                    pass
                await runner()

            task_obj = asyncio.ensure_future(chained())
        else:
            task_obj = asyncio.ensure_future(runner())
        self.chains[chat_id] = task_obj
        task_obj.add_done_callback(lambda _t, key=chat_id: self._clear_chain(key, task_obj))

    def _clear_chain(self, key: str, task: asyncio.Task) -> None:
        if self.chains.get(key) is task:
            self.chains.pop(key, None)

    def start_typing(self, platform: Platform, ref: ChatRef):
        async def loop() -> None:
            while not self.stop.is_set():
                await platform.send_typing(ref)
                await sleep(4500, self.stop)

        task = asyncio.ensure_future(loop())
        return lambda: task.cancel()

    async def _interrupt(self, chat_id: str) -> None:
        abort = self.active_turns.get(chat_id)
        if abort is not None:
            await abort()

    # -- command/menu helpers ------------------------------------------------
    def _cb(self, action: str, value: str | None = None) -> str | None:
        data = action if value is None else f"{action}|{value}"
        return data if len(data.encode()) <= 64 else None

    def _parse_cb(self, data: str) -> dict | None:
        action, _, value = data.partition("|")
        if action == "pg":
            provider, _, page = value.partition("|")
            if not provider or not page.isdigit():
                return None
            return {"a": "page", "p": provider, "n": int(page)}
        if action == "set":
            return {"a": "set", "s": value} if value else None
        if action == "p":
            return {"a": "provider", "p": value} if value else None
        if action in ("cancel", "providers"):
            return {"a": action}
        return None

    async def _provider_menu(self) -> tuple[str, list[list[InlineButton]]]:
        providers = await self.chats.providers()
        rows: list[list[InlineButton]] = []
        for provider in providers:
            data = self._cb("p", provider)
            if data:
                rows.append([InlineButton(text=provider, callback_data=data)])
        rows.append([InlineButton(text="✖ Cancel", callback_data="cancel")])
        body = (
            "Choose a provider:"
            if providers
            else (
                "No providers are configured for GAIA. Run ./install.sh to log in to a featured cloud "
                "provider, a custom OpenAI-compatible server, or download a model with bundled llama.cpp. "
                "Do not use standalone Tau /login — it writes to ~/.tau instead of GAIA's ~/.gaia/agent."
            )
        )
        return f"Current model: {await self.chats.current_model()}\n\n{body}", rows

    async def _model_menu(self, provider: str, page: int) -> tuple[str, list[list[InlineButton]]]:
        models = await self.chats.models(provider)
        pages = max(1, -(-len(models) // MODELS_PER_PAGE))
        current = min(max(0, page), pages - 1)
        window = models[current * MODELS_PER_PAGE : (current + 1) * MODELS_PER_PAGE]
        rows: list[list[InlineButton]] = []
        for label, spec in window:
            data = self._cb("set", spec)
            if data:
                rows.append([InlineButton(text=label, callback_data=data)])
        nav: list[InlineButton] = []
        if current > 0 and (data := self._cb("pg", f"{provider}|{current - 1}")):
            nav.append(InlineButton(text="‹ Prev", callback_data=data))
        if current < pages - 1 and (data := self._cb("pg", f"{provider}|{current + 1}")):
            nav.append(InlineButton(text="Next ›", callback_data=data))
        if nav:
            rows.append(nav)
        rows.append(
            [
                InlineButton(text="‹ Back", callback_data="providers"),
                InlineButton(text="✖ Cancel", callback_data="cancel"),
            ]
        )
        if not models:
            header = f'No models found for provider "{provider}".'
        elif pages > 1:
            header = f"{provider} — choose a model (page {current + 1}/{pages}):"
        else:
            header = f"{provider} — choose a model:"
        return header, rows

    async def _all_model_specs(self) -> list[str]:
        out: list[str] = []
        for provider in await self.chats.providers():
            out.extend(spec for _, spec in await self.chats.models(provider))
        return out

    async def _handle_callback(self, ref: ChatRef, press: CallbackPress) -> None:
        platform = self.platforms[ref.platform]
        action = self._parse_cb(press.data)
        if action is None:
            await platform.answer_callback(press.id, "Unknown action")
            return
        kind = action["a"]
        if kind == "cancel":
            await platform.answer_callback(press.id, "Cancelled")
            if press.messageId is not None:
                await platform.delete_message(ref, press.messageId)
            return
        if kind == "providers":
            await platform.answer_callback(press.id)
            if press.messageId is not None and platform.supports_menu:
                text, rows = await self._provider_menu()
                await platform.edit_menu(ref, press.messageId, text, rows)
            return
        if kind == "provider":
            await platform.answer_callback(press.id)
            if press.messageId is not None and platform.supports_menu:
                text, rows = await self._model_menu(action["p"], 0)
                await platform.edit_menu(ref, press.messageId, text, rows)
            return
        if kind == "page":
            await platform.answer_callback(press.id)
            if press.messageId is not None and platform.supports_menu:
                text, rows = await self._model_menu(action["p"], action["n"])
                await platform.edit_menu(ref, press.messageId, text, rows)
            return
        if kind == "set":
            error = await self.chats.switch_model(action["s"])
            if error:
                await platform.answer_callback(press.id, error[:200])
            else:
                await platform.answer_callback(press.id, f"Model set to {action['s']}")
                if press.messageId is not None and platform.supports_menu:
                    await platform.edit_menu(
                        ref,
                        press.messageId,
                        f"✅ Model set to {action['s']} — active conversations continue on it.",
                        [],
                    )
            return
        await platform.answer_callback(press.id, "Unknown action")

    # -- message handling ----------------------------------------------------
    async def on_message(self, message: ChatMessage) -> None:
        platform = self.platforms.get(message.ref.platform)
        if platform is None:
            return
        try:
            if message.callback is not None:
                chat_id = chat_key(message.ref)
                await self._interrupt(chat_id)
                self._enqueue(
                    chat_id,
                    lambda: self._handle_callback(message.ref, message.callback),
                    on_error=lambda err: self._report_turn_error(message.ref, err),
                )
                return
            prompt = message.text or ""
            if message.voiceFileId:
                if not self.use_stt or not platform.supports_voice:
                    await platform.send_text(
                        message.ref, "Voice messages are disabled — set whisperModel in the config."
                    )
                    return
                stop_typing = self.start_typing(platform, message.ref)
                try:
                    ogg = await platform.get_voice(message.voiceFileId)
                    prompt = await transcribe(ogg, self.config.whisperModel)
                finally:
                    stop_typing()
                if not prompt:
                    return
            if message.attachments and platform.supports_attachments:
                files: list[str] = []
                for attachment in message.attachments:
                    try:
                        path, _, _ = await save_attachment(message.ref, attachment, platform)
                        files.append(Path(path).name)
                    except Exception as err:  # noqa: BLE001
                        print(f"attachment download failed: {err}")
                if files:
                    listing = "\n".join(f"- {f}" for f in files)
                    if prompt:
                        prompt = (
                            f"{prompt}\n\n(The user attached file(s):\n{listing}\nUse open_attachment to read them.)"
                        )
                    else:
                        prompt = (
                            "The user sent file attachment(s) with no message text:\n"
                            f"{listing}\nRead them with open_attachment and respond appropriately."
                        )
            chat_id = chat_key(message.ref)
            was_active = chat_id in self.active_turns
            await self._interrupt(chat_id)
            if prompt == "/stop":
                if message.callback is None:
                    await platform.send_text(message.ref, "Stopped." if was_active else "Nothing running.")
                return
            self._enqueue(
                chat_id,
                lambda: self.handle_message(message, prompt, bool(message.voiceFileId)),
                on_error=lambda err: self._report_turn_error(message.ref, err),
            )
        except Exception as err:  # noqa: BLE001
            print("message handling failed:", err)
            try:
                await self.deliver(message.ref, f"Error: request failed — {_describe_error(err)}. Please resend.")
            except Exception:  # noqa: BLE001
                pass

    async def handle_message(self, msg: ChatMessage, prompt: str, voice: bool) -> None:
        ref = msg.ref
        platform = self.platforms[ref.platform]
        chat_id = chat_key(ref)

        if prompt == "/plan":
            session = await self.chats.get(ref)
            if self.chats.mode_of(ref) == "plan":
                self.chats.set_mode(ref, None)
                self.chats.apply_mode(session, ref)
                await self.chats.swap_model(ref, None)
                session.queue_steering_message(MODE_ENDED, custom_type="plan-mode")
                await platform.send_text(ref, "Exited plan mode.")
            else:
                self.chats.set_mode(ref, "plan")
                self.chats.apply_mode(session, ref)
                await self.chats.swap_model(ref, "plan")
                session.queue_steering_message(PLAN_PROMPT, custom_type="plan-mode")
                await platform.send_text(
                    ref,
                    "📋 Plan mode on. Explore and refine a plan in conversation; write it to disk with "
                    "write_plan. /plan again to exit, /act to implement here, or /delegate <file> to "
                    "implement in a fresh session.",
                )
            return
        if prompt == "/act":
            session = await self.chats.get(ref)
            self.chats.set_mode(ref, "act")
            self.chats.apply_mode(session, ref)
            bash_gate.trust(chat_id)
            await self.chats.swap_model(ref, "act")
            session.queue_steering_message(ACT_PROMPT, custom_type="act-mode")
            await platform.send_text(
                ref,
                "🔧 Act mode on. Bash is fully approved (including destructive commands) — implement the "
                "plan. /done when finished.",
            )
            return
        if prompt == "/done":
            mode = self.chats.mode_of(ref)
            if not mode:
                await platform.send_text(ref, "Not in plan or act mode.")
                return
            session = await self.chats.get(ref)
            self.chats.set_mode(ref, None)
            self.chats.apply_mode(session, ref)
            bash_gate.block(chat_id)
            await self.chats.swap_model(ref, None)
            session.queue_steering_message(MODE_ENDED, custom_type="mode-ended")
            await platform.send_text(ref, "Exited act mode. Bash re-locked." if mode == "act" else "Exited plan mode.")
            return
        if prompt.startswith("/delegate "):
            plan_file = prompt[len("/delegate ") :].strip()
            if not plan_file:
                await platform.send_text(ref, "Usage: /delegate <plan-file> (e.g. add-login.md).")
                return
            stop_typing = self.start_typing(platform, ref)
            try:
                out = await run_delegate(self.config, plan_file)
                await self.deliver(ref, out)
            finally:
                self.active_turns.pop(chat_id, None)
                stop_typing()
            return
        if prompt == "/model":
            if platform.supports_menu:
                text, rows = await self._provider_menu()
                await platform.send_menu(ref, text, rows)
            else:
                specs = "\n".join(await self._all_model_specs())
                await platform.send_text(
                    ref,
                    f"Current model: {await self.chats.current_model()}\n\nAvailable models:\n{specs}\n\n"
                    "Switch with /model provider/id",
                )
            return
        if prompt.startswith("/model "):
            arg = prompt[len("/model ") :].strip()
            if not arg:
                specs = "\n".join(await self._all_model_specs())
                await platform.send_text(
                    ref,
                    f"Current model: {await self.chats.current_model()}\n\nAvailable models:\n{specs}\n\n"
                    "Switch with /model provider/id",
                )
            else:
                error = await self.chats.switch_model(arg)
                await platform.send_text(ref, error or f"Model set to {arg} — active conversations continue on it")
            return
        if prompt == "/refresh":
            error = await self.chats.refresh()
            await platform.send_text(ref, f"Reload failed:\n{error}" if error else "Reloaded provider catalogs.")
            return
        if prompt in ("/start", "/new"):
            self.chats.reset(ref)
            bash_gate.reset(chat_id)
            await platform.send_text(ref, f"Fresh session started — model: {await self.chats.current_model()}")
            return
        if prompt == "/restart":
            await platform.send_text(ref, "Restarting the gateway…")
            self.stop.set()
            return
        if prompt in ("/bash", "/bash on", "/bash off", "/bash force"):
            if self.chats.mode_of(ref) == "plan" and prompt != "/bash off":
                await platform.send_text(
                    ref,
                    "Bash is locked in plan mode. Run /act to implement the plan (bash is approved there), "
                    "or /plan again to exit plan mode first.",
                )
                return
            if prompt == "/bash force":
                if bash_gate.blocked(chat_id):
                    bash_gate.allow(chat_id)
                bash_gate.force_next(chat_id)
                await platform.send_text(
                    ref,
                    "⚠️ Bash force on: the next command the agent runs (including destructive ones) is "
                    "approved once, then this reverts to normal /bash approval.",
                )
                return
            if prompt == "/bash on" or (prompt == "/bash" and bash_gate.blocked(chat_id)):
                bash_gate.allow(chat_id)
                await platform.send_text(
                    ref,
                    "⚠️ Security warning: bash is now ENABLED for this session. The agent can run any "
                    "non-destructive shell command as your user until a new session (/new) starts; destructive "
                    "commands still need /bash force. Turn it back off with /bash off.",
                )
            else:
                bash_gate.block(chat_id)
                await platform.send_text(ref, "Bash is now locked again for this session.")
            return
        if prompt == "/memory":
            file = memory_file_for_chat(ref)
            staged = pending_memory_staged(file)
            snapshot = load_memory(file)
            body = "\n".join(f"- {line}" for line in staged) or "(none)"
            await platform.send_text(
                ref,
                f"Memory:\n{snapshot or '(empty)'}\n\nPending approval:\n{body}\n\n"
                "/memory-approve saves pending entries; /memory-deny discards them.",
            )
            return
        if prompt in ("/memory-approve", "/memory-deny"):
            file = memory_file_for_chat(ref)
            entries = approve_staged_memory(file) if prompt == "/memory-approve" else drop_staged_memory(file)
            if not entries:
                await platform.send_text(ref, "Nothing pending.")
                return
            summary = "\n".join(f"- {line}" for line in entries)
            await platform.send_text(
                ref, f"{'Saved to memory' if prompt == '/memory-approve' else 'Discarded'}:\n{summary}"
            )
            live = self.chats.peek(ref)
            if live is not None:
                prefix = (
                    "User approved memory entries" if prompt == "/memory-approve" else "User rejected memory entries"
                )
                live.queue_steering_message(f"{prefix}:\n{summary}", custom_type="memory")
            return
        if prompt == "/link" or prompt.startswith("/link "):
            if not msg.direct:
                await platform.send_text(
                    ref, "Identity linking works only in 1:1 direct messages between you and the agent."
                )
                return
            code = prompt[len("/link") :].strip()
            if not code:
                generated = create_pending_link(msg)
                await platform.send_text(
                    ref,
                    f"Link code: {generated}\n\nSend /link {generated} in the chat you want to join to this one. "
                    "The code expires in 10 minutes and works once.",
                )
                return
            result = consume_link(code, msg)
            if result.ok:
                await platform.send_text(
                    ref,
                    f"Linked! This chat is now part of identity {result.uid} — memory and recall are shared "
                    "across the linked chats. Run /whoami to see them.",
                )
            else:
                await platform.send_text(ref, f"Could not link: {result.error}")
            return
        if prompt == "/whoami":
            await platform.send_text(ref, whoami(ref))
            return
        if prompt == "/status":
            lines = [
                f"Model: {await self.chats.current_model()}",
                f"Bash: {'locked (approve with /bash)' if bash_gate.blocked(chat_id) else 'approved for this session'}",
            ]
            await platform.send_text(ref, "\n".join(lines))
            return

        # Start typing before the (possibly slow) session build so the chat shows
        # life while the provider resolves, and so a build failure is never silent.
        stop_typing = self.start_typing(platform, ref)
        pending_tools: dict[str, str] = {}

        try:
            try:
                session = await self.chats.get(ref)
            except Exception as err:  # noqa: BLE001 - surface build failures instead of going silent
                await platform.send_text(ref, f"Error: could not start the agent — {_describe_error(err)}")
                return
            warning = self.chats.take_warning(ref)
            if warning:
                await platform.send_text(ref, f"⚠️ {warning}")

            async def abort():
                session.cancel()

            self.active_turns[chat_id] = abort
            before = len(session.messages)
            async for event in session.prompt(prompt):
                kind = getattr(event, "type", "")
                if kind == "tool_execution_start":
                    icon = TOOL_ICONS.get(getattr(event, "tool_name", ""), "🔧")
                    args = getattr(event, "args", None) or {}
                    detail = args.get("query") or args.get("url") or args.get("command") or ""
                    try:
                        message_id = await platform.send_text(
                            ref,
                            f"{icon} {getattr(event, 'tool_name', '')}{': ' + str(detail)[:100] if detail else '…'}",
                        )
                        if message_id:
                            pending_tools[event.tool_call_id] = message_id
                    except Exception:  # noqa: BLE001
                        pass
                elif kind == "tool_execution_end":
                    message_id = pending_tools.pop(getattr(event, "tool_call_id", ""), None)
                    if message_id:
                        try:
                            await platform.delete_message(ref, message_id)
                        except Exception:  # noqa: BLE001
                            pass
            memory_update = take_pending_memory_update()
            if memory_update:
                session.queue_steering_message(memory_update, custom_type="memory")
            outcome = turn_outcome(session, before)
            if outcome.error:
                if outcome.error != "turn aborted":
                    await self.deliver(ref, f"Model error: {outcome.error}")
            else:
                await self.deliver(ref, outcome.text or "(no response)", voice)
        finally:
            self.active_turns.pop(chat_id, None)
            stop_typing()
            for message_id in pending_tools.values():
                try:
                    await platform.delete_message(ref, message_id)
                except Exception:  # noqa: BLE001
                    pass


async def _amain() -> int:
    try:
        config = load_config()
    except ValueError as err:
        print(f"gaia-gateway: {err}", file=sys.stderr)
        return 1
    workspace = workspace_dir(config.workspace)
    workspace.mkdir(parents=True, exist_ok=True, mode=0o700)
    print(f"workspace: {workspace} (no sandbox — the agent runs with your privileges)")

    gateway = Gateway(config, workspace)

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, gateway.stop.set)
        except NotImplementedError:  # pragma: no cover - Windows
            pass

    proxy_url = os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy")
    if proxy_url:
        print(f"using proxy {proxy_url}")

    await gateway.start()
    return 0


def main() -> None:
    raise SystemExit(asyncio.run(_amain()))


if __name__ == "__main__":
    main()
