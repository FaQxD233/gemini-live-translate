"""Gemini Live Translate WebSocket client (port of GeminiLiveTranslateClient.swift).

Runs an asyncio loop in a background thread. Audio capture callbacks feed PCM16
bytes via `send_audio()` which uses `asyncio.run_coroutine_threadsafe`.
"""
from __future__ import annotations

import asyncio
import base64
import inspect
import json
import threading
import time
import traceback
from concurrent.futures import CancelledError
from typing import Optional

import websockets
from PySide6.QtCore import QObject, Signal

from i18n import tr
from settings import DEFAULT_API_BASE, DEFAULT_GEMINI_MODEL, normalize_api_base

# WebSocket path appended to the (scheme-swapped) API base.
GEMINI_WS_PATH = (
    "/ws/google.ai.generativelanguage.v1beta.GenerativeService.BidiGenerateContent"
)
SETUP_TIMEOUT_SEC = 8.0
MAX_PENDING_SENDS = 20
# Max consecutive setup timeouts before giving up (avoids infinite reconnect
# loops on permanent errors like a wrong model name that doesn't return an
# explicit error response).
MAX_SETUP_FAILURES = 3
# Minimum interval between "audio dropped" status emissions (seconds).
DROP_WARN_INTERVAL_SEC = 5.0
WEBSOCKETS_SUPPORTS_PROXY = "proxy" in inspect.signature(websockets.connect).parameters
# A setup handshake alone isn't enough evidence that a connection is healthy.
# Only reset exponential backoff after the socket has remained usable for a
# while, otherwise a server that closes immediately after setup is hammered
# once per second forever.
RECONNECT_STABLE_SEC = 10.0
MAX_RECONNECT_DELAY_SEC = 30.0
# A close that arrives after the session has run this long is treated as a
# server-side lifetime limit (connection rotation, inactivity timeout), not as
# a configuration error, so it is retried whatever the close code. A config
# error then surfaces on the next setup and stops the loop as before.
LONG_LIVED_CONNECTION_SEC = 60.0
# Endpoint loopback delivers no data while the system is silent, and the Live
# API closes a session that receives no client input for about 120 s. Send a
# short block of silence after this many idle seconds to keep it alive.
KEEPALIVE_IDLE_SEC = 10.0
KEEPALIVE_SILENCE = b"\x00" * 3200  # 100 ms of 16 kHz mono PCM16
AUDIO_MIME_TYPE = "audio/pcm;rate=16000"

# RFC 6455 close codes that are reasonable to retry automatically. Unknown
# application / policy codes are treated as permanent so authentication or
# protocol failures don't become reconnect storms.
RECONNECTABLE_CLOSE_CODES = frozenset(
    {1000, 1001, 1006, 1011, 1012, 1013, 1014}
)

# Status kinds emitted on the `status` signal. The HUD maps these to colors
# directly (no string matching on the localized message).
KIND_IDLE = "idle"
KIND_CONNECTING = "connecting"
KIND_CONNECTED = "connected"
KIND_ERROR = "error"
KIND_WARNING = "warning"
KIND_INFO = "info"


def _close_details(exc) -> tuple[Optional[int], str]:
    """Extract a close code/reason across websockets legacy and new APIs."""
    frame = getattr(exc, "rcvd", None)
    code = getattr(frame, "code", None)
    reason = getattr(frame, "reason", "") or ""
    if code is None:
        # Compatibility with the legacy protocol used by websockets < 14.
        code = getattr(exc, "code", None)
        reason = reason or (getattr(exc, "reason", "") or "")
    try:
        code = int(code) if code is not None else None
    except (TypeError, ValueError):
        code = None
    return code, str(reason)


def _is_reconnectable_close_code(code: Optional[int]) -> bool:
    # No received close frame usually means a transient network drop.
    return code is None or code in RECONNECTABLE_CLOSE_CODES


def _should_reset_reconnect_backoff(
    was_connected: bool, connection_duration: float
) -> bool:
    return bool(
        was_connected and connection_duration >= RECONNECT_STABLE_SEC
    )


def _should_reconnect_after_close(
    code: Optional[int], go_away: bool, connection_duration: Optional[float]
) -> bool:
    """Decide whether a closed connection should be reopened automatically.

    connection_duration is None when the close came before setupComplete.
    """
    if go_away:
        return True
    if (
        connection_duration is not None
        and connection_duration >= LONG_LIVED_CONNECTION_SEC
    ):
        return True
    return _is_reconnectable_close_code(code)


def build_audio_message(pcm16_bytes: bytes) -> str:
    return json.dumps(
        {
            "realtimeInput": {
                "audio": {
                    "data": base64.b64encode(pcm16_bytes).decode("ascii"),
                    "mimeType": AUDIO_MIME_TYPE,
                }
            }
        }
    )


def build_setup(
    model: str,
    target_lang: str,
    echo_target_language: bool,
    system_prompt: str = "",
    resumption_handle: Optional[str] = None,
) -> dict:
    """Build the BidiGenerateContentSetup payload (shared with the settings
    dialog's connection test so both always send the same setup)."""
    setup: dict = {
        "model": model or DEFAULT_GEMINI_MODEL,
        "generationConfig": {
            "responseModalities": ["AUDIO"],
            "translationConfig": {
                "targetLanguageCode": target_lang,
                "echoTargetLanguage": bool(echo_target_language),
            },
        },
        "inputAudioTranscription": {},
        "outputAudioTranscription": {},
        # Server defaults: triggerTokens = 80% of the context window,
        # targetTokens = triggerTokens / 2. Explicit "0" values are now
        # rejected with close 1007 "trigger_tokens must be positive".
        "contextWindowCompression": {"slidingWindow": {}},
        # Ask for resumption handles; models that issue them let a reconnect
        # keep the session context.
        "sessionResumption": (
            {"handle": resumption_handle} if resumption_handle else {}
        ),
    }
    instruction = (system_prompt or "").strip()
    if instruction:
        setup["systemInstruction"] = {"parts": [{"text": instruction}]}
    return setup


class GeminiClient(QObject):
    # UI-facing signals (emitted from the asyncio thread; Qt cross-thread safe).
    # status: (session_id, kind, message)  — kind is one of KIND_* above,
    # message is already localized via i18n.tr().
    inputTranscript = Signal(int, str)
    outputTranscript = Signal(int, str)
    audioChunk = Signal(int, bytes)
    status = Signal(int, str, str)
    stats = Signal(int, int, int)  # (session_id, pending_sends, total_dropped)
    connected = Signal(int)
    disconnected = Signal(int, str)
    playbackInterrupted = Signal(int)
    # Emitted for both user stops and error exits, after the worker reference
    # has been cleared and a replacement session can safely start.
    sessionFinished = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._ws: Optional[websockets.WebSocketClientProtocol] = None
        self._thread: Optional[threading.Thread] = None
        self._main_task: Optional[asyncio.Task] = None
        self._api_key = ""
        self._api_base = DEFAULT_API_BASE
        self._target_lang = "es"
        self._system_prompt = ""
        self._echo = False
        self._model = DEFAULT_GEMINI_MODEL
        self._running = False
        self._state_lock = threading.Lock()
        self._stop_event = threading.Event()
        self._session_id = 0
        self._send_generation = 0
        self._pending_sends = 0
        self._consecutive_setup_failures = 0
        self._last_drop_warn = 0.0
        self._last_start_error = ""
        self._last_connection_duration = 0.0
        # P-6: cumulative count of audio chunks dropped due to network
        # backpressure for this session. Reset on start().
        self._total_dropped = 0
        # Latest resumable handle from sessionResumptionUpdate. Reset on
        # start(); reused by automatic reconnects within one session.
        self._resume_handle: Optional[str] = None
        # Set when the server sends goAway for the current connection.
        self._go_away = False
        # monotonic() of the last realtimeInput sent (audio or keepalive).
        self._last_input_sent = 0.0

    def configure(
        self,
        api_key: str,
        target_lang: str,
        system_prompt: str,
        echo_target_language: bool,
        api_base: str = DEFAULT_API_BASE,
        model: str = DEFAULT_GEMINI_MODEL,
    ) -> None:
        self._api_key = api_key.strip()
        self._api_base = normalize_api_base(api_base)
        self._target_lang = target_lang
        self._system_prompt = system_prompt
        self._echo = echo_target_language
        self._model = (model or DEFAULT_GEMINI_MODEL).strip()

    def _build_ws_url(self) -> str:
        """Build the WebSocket URL from the configured API base.
        https://... → wss://...
        http://...  → ws://...
        anything else is passed through as-is (let user specify wss://).
        """
        base = (self._api_base or DEFAULT_API_BASE).rstrip("/")
        if base.startswith("https://"):
            ws = "wss://" + base[len("https://"):]
        elif base.startswith("http://"):
            ws = "ws://" + base[len("http://"):]
        else:
            ws = base
        return f"{ws}{GEMINI_WS_PATH}?key={self._api_key}"

    def start(self) -> Optional[int]:
        with self._state_lock:
            self._last_start_error = ""
            if self._running:
                self._last_start_error = "Gemini session is already running"
                return None
            if self._thread is not None and self._thread.is_alive():
                self._last_start_error = "Previous Gemini session is still stopping"
                return None
            self._session_id += 1
            session_id = self._session_id
            self._send_generation += 1
            self._pending_sends = 0
            self._consecutive_setup_failures = 0
            self._total_dropped = 0
            self._last_connection_duration = 0.0
            self._resume_handle = None
            self._go_away = False
            self._stop_event.clear()
            self._running = True
            self._thread = threading.Thread(
                target=self._run_loop,
                args=(session_id,),
                daemon=True,
            )
            thread = self._thread
        thread.start()
        return session_id

    def last_start_error(self) -> str:
        with self._state_lock:
            return self._last_start_error

    def is_stopping(self) -> bool:
        """Return True while an old worker is winding down."""
        with self._state_lock:
            return bool(
                not self._running
                and self._thread is not None
                and self._thread.is_alive()
            )

    def stop(self) -> None:
        with self._state_lock:
            thread = self._thread
            if not self._running and not (thread is not None and thread.is_alive()):
                return
            self._running = False
            self._stop_event.set()
            loop = self._loop
            ws = self._ws
            main_task = self._main_task
        if loop:
            try:
                def _request_stop() -> None:
                    if main_task is not None and not main_task.done():
                        main_task.cancel()
                    elif ws is not None:
                        asyncio.create_task(self._shutdown(ws))

                loop.call_soon_threadsafe(_request_stop)
            except Exception:
                pass

    def send_audio(self, pcm16_bytes: bytes, session_id: Optional[int] = None) -> None:
        """Thread-safe: called from audio capture callback thread."""
        if not pcm16_bytes:
            return
        text = build_audio_message(pcm16_bytes)
        drop_warn = False
        emit_stats = False
        should_send = False
        with self._state_lock:
            loop = self._loop
            ws = self._ws
            current_session_id = self._session_id
            send_generation = self._send_generation
            if session_id is not None and session_id != current_session_id:
                return
            session_id = current_session_id
            if not self._running or not loop or not ws:
                return
            if self._pending_sends >= MAX_PENDING_SENDS:
                # Backpressure: too many in-flight sends. Drop this chunk
                # but warn the user (throttled) so they know audio is lagging.
                self._total_dropped += 1
                now = time.monotonic()
                if now - self._last_drop_warn >= DROP_WARN_INTERVAL_SEC:
                    self._last_drop_warn = now
                    drop_warn = True
                emit_stats = True
            else:
                self._pending_sends += 1
                self._last_input_sent = time.monotonic()
                should_send = True

        if drop_warn:
            self.status.emit(
                session_id, KIND_WARNING, tr("status.network_slow")
            )
        if emit_stats:
            self.stats.emit(session_id, self._pending_sends, self._total_dropped)
        if not should_send:
            return
        try:
            future = asyncio.run_coroutine_threadsafe(ws.send(text), loop)
            future.add_done_callback(
                lambda fut, sid=session_id, gen=send_generation: self._on_send_done(
                    fut, sid, gen
                )
            )
        except Exception as e:
            self._decrement_pending_send(send_generation)
            self.status.emit(
                session_id, KIND_ERROR, tr("status.send_failed", msg=str(e))
            )

    def _decrement_pending_send(self, send_generation: int) -> None:
        with self._state_lock:
            if send_generation == self._send_generation and self._pending_sends > 0:
                self._pending_sends -= 1

    def _on_send_done(self, future, session_id: int, send_generation: int) -> None:
        self._decrement_pending_send(send_generation)
        try:
            exc = future.exception()
        except CancelledError:
            return
        except Exception:
            return
        if isinstance(exc, websockets.ConnectionClosed):
            # The receive loop reports the close and reconnects (e.g. a
            # goAway rotation); a per-chunk error here would only flash red.
            return
        if exc is not None and self._is_active(session_id):
            self.status.emit(
                session_id, KIND_ERROR, tr("status.send_failed", msg=str(exc))
            )

    def _is_active(self, session_id: int) -> bool:
        with self._state_lock:
            return (
                self._running
                and self._session_id == session_id
                and not self._stop_event.is_set()
            )

    # ---------- internal ----------

    def _run_loop(self, session_id: int) -> None:
        loop = asyncio.new_event_loop()
        with self._state_lock:
            if self._session_id != session_id:
                loop.close()
                return
            self._loop = loop
        asyncio.set_event_loop(loop)
        reconnect_delay = 1.0
        try:
            while self._is_active(session_id):
                self._was_connected = False
                task = loop.create_task(self._main(session_id))
                with self._state_lock:
                    if self._session_id == session_id:
                        self._main_task = task
                try:
                    loop.run_until_complete(task)
                except asyncio.CancelledError:
                    # stop() cancels the active connect / receive task so a
                    # replacement session doesn't have to wait for timeouts.
                    if self._is_active(session_id):
                        self._last_error = "Gemini session was cancelled"
                        self._reconnect_ok = False
                except Exception as e:
                    self.status.emit(
                        session_id, KIND_ERROR, tr("status.gemini_error", msg=str(e))
                    )
                    self._last_error = str(e)
                    self._reconnect_ok = False
                finally:
                    with self._state_lock:
                        if self._main_task is task:
                            self._main_task = None

                if not self._is_active(session_id):
                    break  # user-initiated stop

                if not getattr(self, "_reconnect_ok", False):
                    break  # non-reconnectable error (e.g. bad API key)

                if (
                    self._go_away
                    and self._last_connection_duration >= RECONNECT_STABLE_SEC
                ):
                    # Planned connection rotation announced by the server:
                    # reopen at once (with the resumption handle, if any).
                    # A goAway right after setup falls through to backoff.
                    reconnect_delay = 1.0
                    continue

                # Reset only after a stable connection. A socket that finishes
                # setup and immediately closes must continue backing off.
                if _should_reset_reconnect_backoff(
                    getattr(self, "_was_connected", False),
                    self._last_connection_duration,
                ):
                    reconnect_delay = 1.0

                self.status.emit(
                    session_id,
                    KIND_CONNECTING,
                    tr("status.reconnecting", secs=int(reconnect_delay)),
                )
                # threading.Event.wait() wakes immediately on stop(), unlike
                # a fixed asyncio sleep running between connection tasks.
                self._stop_event.wait(reconnect_delay)
                reconnect_delay = min(
                    reconnect_delay * 2, MAX_RECONNECT_DELAY_SEC
                )

            # Emit disconnected only on error exit (not user stop)
            should_emit = False
            with self._state_lock:
                if self._session_id == session_id and self._running:
                    self._running = False
                    should_emit = True
            if should_emit:
                # _last_error holds a raw (non-localized) reason when set;
                # main.py decides how to localize it for display. Leaving it
                # empty lets the HUD show a plain "Disconnected" message.
                reason = getattr(self, "_last_error", "")
                self.disconnected.emit(session_id, reason)
        finally:
            pending_tasks = [
                task for task in asyncio.all_tasks(loop) if not task.done()
            ]
            for pending in pending_tasks:
                pending.cancel()
            if pending_tasks:
                loop.run_until_complete(
                    asyncio.gather(*pending_tasks, return_exceptions=True)
                )
            loop.close()
            emit_finished = False
            with self._state_lock:
                if self._session_id == session_id:
                    self._loop = None
                    self._ws = None
                    self._main_task = None
                    self._send_generation += 1
                    self._pending_sends = 0
                    if self._thread is threading.current_thread():
                        self._thread = None
                    emit_finished = True
            if emit_finished:
                self.sessionFinished.emit(session_id)

    async def _main(self, session_id: int) -> None:
        url = self._build_ws_url()
        self._last_error = ""
        self._reconnect_ok = True
        self._last_connection_duration = 0.0
        self._go_away = False
        used_handle = self._resume_handle
        connected_at: Optional[float] = None
        keepalive_task: Optional[asyncio.Task] = None
        connect_kwargs = {
            "max_size": 2 ** 22,
            "open_timeout": SETUP_TIMEOUT_SEC,
            "close_timeout": 2.0,
            "ping_interval": 20,
            "ping_timeout": 20,
        }
        if WEBSOCKETS_SUPPORTS_PROXY:
            connect_kwargs["proxy"] = True
        try:
            async with websockets.connect(url, **connect_kwargs) as ws:
                if not self._is_active(session_id):
                    return
                with self._state_lock:
                    if self._session_id == session_id:
                        self._ws = ws
                        self._send_generation += 1
                        self._pending_sends = 0
                self.status.emit(
                    session_id, KIND_CONNECTING, tr("status.socket_opened")
                )
                await self._send_setup()
                try:
                    await asyncio.wait_for(
                        self._wait_for_setup_complete(session_id),
                        timeout=SETUP_TIMEOUT_SEC,
                    )
                except asyncio.TimeoutError:
                    self._consecutive_setup_failures += 1
                    if self._consecutive_setup_failures >= MAX_SETUP_FAILURES:
                        self.status.emit(
                            session_id,
                            KIND_ERROR,
                            tr("status.setup_timeout_final"),
                        )
                        self._last_error = "Setup timed out (repeated)"
                        self._reconnect_ok = False
                    else:
                        self.status.emit(
                            session_id,
                            KIND_ERROR,
                            tr(
                                "status.setup_timeout",
                                n=self._consecutive_setup_failures,
                                total=MAX_SETUP_FAILURES,
                            ),
                        )
                        self._last_error = "Setup timed out"
                        self._reconnect_ok = True
                    return
                # Reset the failure counter once setup succeeds.
                self._consecutive_setup_failures = 0
                if not self._is_active(session_id):
                    return
                self.status.emit(
                    session_id, KIND_CONNECTING, tr("status.session_ready")
                )
                self.connected.emit(session_id)
                self._was_connected = True
                connected_at = time.monotonic()
                self._last_input_sent = connected_at
                keepalive_task = asyncio.create_task(
                    self._keepalive(session_id, ws)
                )

                async for raw in ws:
                    await self._handle_message(session_id, raw)
                    if not self._is_active(session_id):
                        break
                    if self._go_away:
                        # Leaving the context closes this socket; _run_loop
                        # then opens a replacement immediately.
                        break
        except websockets.ConnectionClosed as e:
            code, reason = _close_details(e)
            duration = (
                time.monotonic() - connected_at
                if connected_at is not None
                else None
            )
            self._reconnect_ok = _should_reconnect_after_close(
                code, self._go_away, duration
            )
            if self._reconnect_ok:
                self._last_error = ""
            else:
                detail = f"WebSocket close code {code}"
                if reason:
                    detail += f": {reason}"
                self._last_error = detail
                self.status.emit(
                    session_id,
                    KIND_ERROR,
                    tr("status.connection_closed", detail=detail),
                )
        except OSError as e:
            # Network errors (DNS failure, connection refused, host unreachable,
            # etc.) are potentially transient — allow reconnection with backoff.
            self.status.emit(
                session_id, KIND_ERROR, tr("status.gemini_network_error", msg=str(e))
            )
            self._last_error = str(e)
            self._reconnect_ok = True
        except Exception as e:
            self.status.emit(
                session_id, KIND_ERROR, tr("status.gemini_error", msg=str(e))
            )
            self._last_error = str(e)
            self._reconnect_ok = False
        finally:
            if keepalive_task is not None:
                keepalive_task.cancel()
                await asyncio.gather(keepalive_task, return_exceptions=True)
            if connected_at is not None:
                self._last_connection_duration = max(
                    0.0, time.monotonic() - connected_at
                )
            if (
                used_handle
                and connected_at is None
                and not self._reconnect_ok
                and self._is_active(session_id)
            ):
                # Resuming with an expired / rejected handle must not end the
                # session: drop the handle and retry once as a new session.
                self._resume_handle = None
                self._reconnect_ok = True
                self._last_error = ""
            with self._state_lock:
                if self._session_id == session_id:
                    self._ws = None
                    self._send_generation += 1
                    self._pending_sends = 0

    async def _send_setup(self) -> None:
        setup = build_setup(
            self._model,
            self._target_lang,
            self._echo,
            self._system_prompt,
            self._resume_handle,
        )
        await self._send_json({"setup": setup})

    async def _keepalive(self, session_id: int, ws) -> None:
        """Send 100 ms of silence whenever no input was sent for a while."""
        message = build_audio_message(KEEPALIVE_SILENCE)
        while self._is_active(session_id):
            await asyncio.sleep(1.0)
            if time.monotonic() - self._last_input_sent < KEEPALIVE_IDLE_SEC:
                continue
            self._last_input_sent = time.monotonic()
            try:
                await ws.send(message)
            except websockets.ConnectionClosed:
                return

    async def _wait_for_setup_complete(self, session_id: int) -> None:
        while True:
            raw = await self._ws.recv()
            try:
                root = json.loads(raw)
            except Exception:
                continue
            if not isinstance(root, dict):
                continue
            err = root.get("error")
            if isinstance(err, dict):
                raise RuntimeError(f"Gemini error: {err.get('message', 'Unknown')}")
            if "setupComplete" in root:
                return
            await self._handle_root(session_id, root)

    async def _handle_message(self, session_id: int, raw) -> None:
        try:
            root = json.loads(raw)
        except Exception as e:
            self.status.emit(
                session_id, KIND_ERROR, tr("status.parse_failed", msg=str(e))
            )
            return
        await self._handle_root(session_id, root)

    async def _handle_root(self, session_id: int, root) -> None:
        if not isinstance(root, dict):
            return
        err = root.get("error")
        if isinstance(err, dict):
            message = err.get("message", "Unknown Gemini error")
            self.status.emit(
                session_id, KIND_ERROR, tr("status.gemini_error", msg=message)
            )
            raise RuntimeError(message)
        go_away = root.get("goAway")
        if isinstance(go_away, dict):
            # The server will end this connection soon (lifetime limit).
            # _main closes it and _run_loop reconnects immediately.
            self._go_away = True
            self.status.emit(session_id, KIND_CONNECTING, tr("status.go_away"))
            return
        resumption = root.get("sessionResumptionUpdate")
        if isinstance(resumption, dict):
            handle = resumption.get("newHandle")
            if resumption.get("resumable") and isinstance(handle, str) and handle:
                self._resume_handle = handle
            return
        content = root.get("serverContent")
        if not isinstance(content, dict):
            return

        interrupted = content.get("interrupted") is True
        if interrupted:
            self.playbackInterrupted.emit(session_id)

        it = content.get("inputTranscription")
        if isinstance(it, dict) and it.get("text"):
            self.inputTranscript.emit(session_id, it["text"])

        ot = content.get("outputTranscription")
        if isinstance(ot, dict) and ot.get("text"):
            self.outputTranscript.emit(session_id, ot["text"])

        # An interrupted model turn is no longer valid for playback. Ignore
        # any stale parts bundled into the same server message after asking
        # the UI to clear audio that was already queued.
        if interrupted:
            return

        model_turn = content.get("modelTurn")
        if isinstance(model_turn, dict):
            parts = model_turn.get("parts") or []
            for part in parts:
                if not isinstance(part, dict):
                    continue
                inline = part.get("inlineData")
                if isinstance(inline, dict) and inline.get("data"):
                    try:
                        audio = base64.b64decode(inline["data"])
                        self.audioChunk.emit(session_id, audio)
                    except Exception:
                        traceback.print_exc()
                if part.get("text"):
                    self.outputTranscript.emit(session_id, part["text"])

    async def _send_json(self, obj: dict) -> None:
        if not self._ws:
            raise RuntimeError("Not connected")
        await self._ws.send(json.dumps(obj))

    async def _shutdown(self, ws) -> None:
        try:
            await ws.close()
        except Exception:
            pass
