"""Local Telegram bot registry. Tokens are encrypted for the Windows user."""
from __future__ import annotations

import base64
import ctypes
import json
import os
import re
import sys
from ctypes import wintypes
from pathlib import Path


def _path() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / ".local" / "share")
    return Path(base) / "ClippingStudio" / "telegram_bots.json"


class _Blob(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_byte))]


def _crypt(data: bytes, decrypt: bool = False) -> bytes:
    if sys.platform != "win32":
        raise RuntimeError("Saved bot registration currently requires Windows. Use .env on this computer.")
    crypt32 = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    operation = crypt32.CryptUnprotectData if decrypt else crypt32.CryptProtectData
    operation.argtypes = [ctypes.POINTER(_Blob), ctypes.c_void_p, ctypes.c_void_p,
                          ctypes.c_void_p, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(_Blob)]
    operation.restype = wintypes.BOOL
    kernel32.LocalFree.argtypes = [ctypes.c_void_p]
    kernel32.LocalFree.restype = ctypes.c_void_p
    source = ctypes.create_string_buffer(data)
    incoming = _Blob(len(data), ctypes.cast(source, ctypes.POINTER(ctypes.c_byte)))
    outgoing = _Blob()
    if not operation(ctypes.byref(incoming), None, None, None, None, 1, ctypes.byref(outgoing)):
        raise RuntimeError("Windows could not unlock the saved bot token for this user.")
    try:
        return ctypes.string_at(outgoing.data, outgoing.size)
    finally:
        kernel32.LocalFree(ctypes.cast(outgoing.data, ctypes.c_void_p))


def _read() -> dict[str, dict]:
    path = _path()
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise ValueError("Saved Telegram bot registry is invalid.")
    return data


def _write(records: dict[str, dict]) -> None:
    path = _path()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def list_bots() -> list[dict]:
    return sorted(({k: value.get(k, "") for k in ("streamer", "chat_id", "username", "account_label")}
                   for value in _read().values()), key=lambda row: row["streamer"].casefold())


def routes() -> dict[str, tuple[str, str]]:
    records = _read()
    result = {}
    for key, row in records.items():
        token = _crypt(base64.b64decode(row["encrypted_token"], validate=True), decrypt=True).decode("utf-8")
        result[key] = (token, str(row["chat_id"]))
    return result


def find_chats(token: str) -> dict:
    """Read bot identity and recent private chats. No Telegram message is sent."""
    from .telegram_delivery import call
    token = token.strip()
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
        raise ValueError("Paste the complete API token from BotFather.")
    from .telegram_buttons import POLLER, SEEN
    bot = call(token, "getMe")
    with POLLER.paused():  # the button poller reads saved bots' updates too: not at the same time
        updates = call(token, "getUpdates", {"allowed_updates": '["message","callback_query"]'})
    chats = {str(item["message"]["chat"]["id"]): item["message"]["chat"]
             for item in updates if item.get("message", {}).get("chat", {}).get("type") == "private"}
    chats.update(SEEN.get(token, {}))  # /start messages the poller already read
    return {"username": bot.get("username", ""),
            "chats": [{"id": chat_id, "name": chat.get("first_name", "")}
                      for chat_id, chat in chats.items()]}


def register(streamer: str, token: str, chat_id: str, account_label: str = "") -> dict:
    from .telegram_delivery import call
    streamer = " ".join(streamer.split())[:100]
    token = token.strip()
    chat_id = str(chat_id).strip()
    if not streamer:
        raise ValueError("Choose a streamer channel name.")
    if not re.fullmatch(r"\d+:[A-Za-z0-9_-]{20,}", token):
        raise ValueError("Paste the complete API token from BotFather.")
    if not chat_id.isdecimal():
        raise ValueError("Choose your private chat ID.")
    bot = call(token, "getMe")
    chat = call(token, "getChat", {"chat_id": chat_id})
    if chat.get("type") != "private":
        raise ValueError("Choose a private chat with this bot.")
    records = _read()
    key = streamer.casefold()
    records[key] = {"streamer": streamer, "chat_id": chat_id,
                    "username": bot.get("username", ""),
                    "account_label": " ".join(account_label.split())[:80],
                    "encrypted_token": base64.b64encode(_crypt(token.encode("utf-8"))).decode("ascii")}
    _write(records)
    return {k: records[key][k] for k in ("streamer", "chat_id", "username", "account_label")}


def unregister(streamer: str) -> None:
    records = _read()
    key = streamer.casefold().strip()
    if key not in records:
        raise ValueError("That streamer bot is no longer registered.")
    del records[key]
    _write(records)
