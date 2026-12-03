"""Supabase metadata store. Video files and processing remain on this PC."""
from __future__ import annotations

import uuid

import requests

from .common import env, load_env


def configured() -> bool:
    load_env()
    values = [env("SUPABASE_URL"), env("SUPABASE_SERVICE_ROLE_KEY"), env("SUPABASE_OWNER_ID")]
    if any(values) and not all(values):
        raise RuntimeError("Set SUPABASE_URL, SUPABASE_SERVICE_ROLE_KEY, and SUPABASE_OWNER_ID together.")
    if all(values):
        uuid.UUID(values[2])
    return all(values)


def _request(method: str, path: str, *, params=None, payload=None):
    base = env("SUPABASE_URL", "").rstrip("/")
    if not base.startswith("https://"):
        raise RuntimeError("SUPABASE_URL must use HTTPS.")
    token = env("SUPABASE_SERVICE_ROLE_KEY", "")
    try:
        response = requests.request(method, base + "/rest/v1/" + path,
                                    headers={"apikey": token, "Authorization": "Bearer " + token,
                                             "Content-Type": "application/json"},
                                    params=params, json=payload, timeout=30)
        response.raise_for_status()
        return response.json() if response.content else None
    except requests.RequestException as exc:
        # requests errors can include a URL; never include keys or response bodies.
        raise RuntimeError(f"Supabase metadata request failed (HTTP {getattr(exc.response, 'status_code', 'network')}).") from None


def read_collection(name: str) -> dict[str, dict]:
    """Return keyed JSON records; fail closed rather than silently using stale local data."""
    if not configured():
        raise RuntimeError("Supabase is not configured.")
    result = {}
    offset = 0
    while True:
        page = _request("GET", "app_records", params={"select": "record_key,data",
                        "owner_id": "eq." + env("SUPABASE_OWNER_ID"),
                        "collection": "eq." + name, "order": "record_key.asc",
                        "limit": 1000, "offset": offset}) or []
        result.update({row["record_key"]: row["data"] for row in page})
        if len(page) < 1000:
            return result
        offset += len(page)


def replace_collection(name: str, records: dict[str, dict]) -> None:
    """Replace one collection in a database transaction."""
    if not configured():
        raise RuntimeError("Supabase is not configured.")
    if not isinstance(records, dict) or any(not isinstance(k, str) or not isinstance(v, dict)
                                            for k, v in records.items()):
        raise ValueError("Records must be keyed JSON objects.")
    _request("POST", "rpc/replace_app_collection", payload={"p_owner_id": env("SUPABASE_OWNER_ID"),
             "p_collection": name, "p_records": records})
