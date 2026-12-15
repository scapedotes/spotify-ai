"""Antigravity CLI (``agy``) LLM client.

Antigravity (agy) is a local coding-agent CLI rather than an HTTP endpoint, so
this client shells out to ``agy --dangerously-skip-permissions -p <prompt>``
and returns its printed answer.  It plugs into the same ``LLMClient`` contract
as every other rail, which lets the chatbox offer "AGY" next to OpenCode Go,
LiteLLM and Hermes without a second request path.

The binary is resolved from ``AGY_BIN``, then ``PATH``, then ``~/.local/bin/agy``.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import tempfile
from collections.abc import AsyncGenerator
from pathlib import Path
from typing import Any, Dict, List

from spotify_ai.ai.abstract.interfaces import (
    LLMClient,
    LLMConfig,
    LLMResponse,
)

logger = logging.getLogger(__name__)

_DEFAULT_TIMEOUT = 180.0
#: Model aliases that mean "let agy pick its own default model".
_AUTO_MODELS = frozenset({"", "agy", "auto", "agy-auto", "default"})


def resolve_agy_bin(config: Dict[str, Any] | None = None) -> str:
    """Return the path to the agy executable, or ``""`` when none exists."""
    candidates: list[str] = []
    if config:
        configured = str(config.get("agy_bin") or "").strip()
        if configured:
            candidates.append(configured)
    env_bin = os.environ.get("AGY_BIN", "").strip()
    if env_bin:
        candidates.append(env_bin)
    found = shutil.which("agy")
    if found:
        candidates.append(found)
    candidates.append(str(Path.home() / ".local" / "bin" / "agy"))
    for candidate in candidates:
        path = Path(candidate).expanduser()
        if path.is_file() and os.access(path, os.X_OK):
            return str(path)
    return ""


class AgyConfig(LLMConfig):
    """Configuration for the Antigravity CLI client."""

    def __init__(self, model_id: str = "", agy_bin: str = "", timeout: float = 0.0):
        self.model_id = model_id
        self.agy_bin = agy_bin
        self.timeout = timeout or _DEFAULT_TIMEOUT

    def get_config(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id,
            "agy_bin": self.agy_bin,
            "timeout": self.timeout,
        }


class AgyCLIClient(LLMClient):
    """LLM client backed by the local ``agy`` CLI."""

    def __init__(self, config: Dict[str, Any]) -> None:
        self._model_id = str(config.get("model_id") or config.get("model") or "")
        self._agy_bin = str(config.get("agy_bin") or "") or resolve_agy_bin(config)
        try:
            self._timeout = float(config.get("timeout") or _DEFAULT_TIMEOUT)
        except TypeError, ValueError:
            self._timeout = _DEFAULT_TIMEOUT

    # ── prompt shaping ─────────────────────────────────────────────────────
    @staticmethod
    def _flatten(content: Any) -> str:
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            pieces: list[str] = []
            for part in content:
                if isinstance(part, dict) and part.get("type") == "text":
                    pieces.append(str(part.get("text") or ""))
                elif isinstance(part, str):
                    pieces.append(part)
            return "\n".join(pieces)
        return "" if content is None else str(content)

    def _build_prompt(self, system_prompt: str, messages: List[Dict[str, Any]]) -> str:
        parts: list[str] = []
        if system_prompt:
            parts.append(system_prompt.strip())
        for message in messages:
            role = str(message.get("role") or "user")
            text = self._flatten(message.get("content")).strip()
            if not text:
                continue
            if role == "user":
                parts.append(text)
            else:
                parts.append(f"[{role}] {text}")
        return "\n\n".join(part for part in parts if part).strip() or "Reply OK."

    def _command(self, prompt: str) -> list[str]:
        command = [self._agy_bin, "--dangerously-skip-permissions"]
        if self._model_id.strip().lower() not in _AUTO_MODELS:
            command.extend(["--model", self._model_id])
        command.extend(["-p", prompt])
        return command

    # ── public API ─────────────────────────────────────────────────────────
    async def invoke(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> str:
        if not self._agy_bin:
            raise RuntimeError("agy CLI not found: install Antigravity or set AGY_BIN")
        prompt = self._build_prompt(system_prompt, messages)
        # Files, not pipes: agy can leave a helper child alive holding an
        # inherited stdout/stderr pipe open, which would make ``communicate()``
        # wait for EOF even after the main process already exited.
        with tempfile.TemporaryFile() as out_file, tempfile.TemporaryFile() as err_file:
            try:
                process = await asyncio.create_subprocess_exec(
                    *self._command(prompt),
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=out_file,
                    stderr=err_file,
                    start_new_session=True,
                )
            except OSError as exc:
                raise RuntimeError(f"could not start agy CLI: {exc}") from exc
            try:
                await asyncio.wait_for(process.wait(), timeout=self._timeout)
            except asyncio.TimeoutError as exc:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                await process.wait()
                raise RuntimeError(
                    f"agy CLI timed out after {self._timeout:.0f}s"
                ) from exc
            out_file.seek(0)
            text = out_file.read().decode("utf-8", "replace").strip()
            err_file.seek(0)
            detail = err_file.read().decode("utf-8", "replace").strip()[-500:]
        if process.returncode != 0 and not text:
            raise RuntimeError(
                f"agy CLI exited with code {process.returncode}: {detail}"
            )
        return text

    async def invoke_with_tools(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        tools: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> LLMResponse:
        text = await self.invoke(system_prompt, messages, max_tokens, **kwargs)
        return LLMResponse(text=text, tool_calls=[], stop_reason="end_turn")

    async def stream(
        self,
        system_prompt: str,
        messages: List[Dict[str, Any]],
        max_tokens: int = 4096,
        **kwargs: Any,
    ) -> AsyncGenerator[str, None]:
        text = await self.invoke(system_prompt, messages, max_tokens, **kwargs)
        if text:
            yield text

    async def health_check(self) -> bool:
        if not self._agy_bin:
            return False
        try:
            process = await asyncio.create_subprocess_exec(
                self._agy_bin,
                "--version",
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                start_new_session=True,
            )
            await asyncio.wait_for(process.wait(), timeout=15.0)
            return process.returncode == 0
        except OSError, asyncio.TimeoutError:
            return False
