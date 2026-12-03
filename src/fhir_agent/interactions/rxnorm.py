"""Minimal async RxNorm API client, used offline to build the interaction index (never at tool time).

Only the calls the index build needs: a product's ingredients, a name -> RxCUI lookup, concept properties
and the RxNorm data version. Responses are cached on disk (one JSON file per request) so a rebuild is
repeatable and doesn't re-query NLM. The base URL is configurable (`RXNORM_BASE_URL`): NLM renames the
RxNav suite to "RxNorm Tools" on 2027-02-10, and whether the REST base changes is UNVERIFIED
(docs/phase0-research.md section 6). NLM asks clients to stay under 20 requests/second; we default to 8.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

DEFAULT_BASE_URL = "https://rxnav.nlm.nih.gov/REST"
JSON = dict[str, Any]


class RxNormError(Exception):
    pass


class RxNormClient:
    def __init__(
        self,
        base_url: str | None = None,
        *,
        cache_dir: Path | None = None,
        rate_per_s: float = 8.0,
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = (base_url or os.environ.get("RXNORM_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
        self.cache_dir = cache_dir
        self._interval = 1.0 / rate_per_s
        self._lock = asyncio.Lock()
        self._next_at = 0.0
        self.requests = 0
        self.cache_hits = 0
        self._http = httpx.AsyncClient(timeout=timeout, transport=transport)

    async def __aenter__(self) -> RxNormClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self._http.aclose()

    async def get(self, path: str, params: dict[str, str] | None = None) -> JSON:
        query = urlencode(sorted((params or {}).items()))
        key = f"{path}?{query}"
        cached = self._cache_path(key)
        if cached and cached.exists():
            self.cache_hits += 1
            data: JSON = json.loads(cached.read_text())["response"]
            return data
        for attempt in range(4):
            async with self._lock:  # simple global pacing
                wait = self._next_at - time.monotonic()
                if wait > 0:
                    await asyncio.sleep(wait)
                self._next_at = time.monotonic() + self._interval
            try:
                r = await self._http.get(f"{self.base_url}{path}", params=params)
            except httpx.TransportError as e:
                if attempt == 3:
                    raise RxNormError(f"{key}: {e!r}") from e
                await asyncio.sleep(2**attempt)
                continue
            self.requests += 1
            if r.status_code in (429, 500, 502, 503, 504) and attempt < 3:
                await asyncio.sleep(2**attempt)
                continue
            if r.status_code != 200:
                raise RxNormError(f"{key}: HTTP {r.status_code}")
            data = r.json()
            if cached:
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_text(json.dumps({"request": key, "response": data}))
            return data
        raise RxNormError(f"{key}: retries exhausted")

    def _cache_path(self, key: str) -> Path | None:
        if self.cache_dir is None:
            return None
        return self.cache_dir / f"{hashlib.sha256(key.encode()).hexdigest()[:32]}.json"

    async def version(self) -> str:
        """Live call, never cached: the RxNorm data release the build used."""
        r = await self._http.get(f"{self.base_url}/version.json")
        r.raise_for_status()
        v: JSON = r.json()
        return f"{v.get('version')} (API {v.get('apiVersion')})"

    async def properties(self, rxcui: str) -> JSON | None:
        data = await self.get(f"/rxcui/{rxcui}/properties.json")
        props: JSON | None = data.get("properties")
        return props

    async def history_status(self, rxcui: str) -> JSON:
        data = await self.get(f"/rxcui/{rxcui}/historystatus.json")
        status: JSON = data.get("rxcuiStatusHistory") or {}
        return status

    async def ingredients(self, rxcui: str) -> list[JSON]:
        """Ingredient (TTY=IN) concepts of a product RxCUI; an ingredient RxCUI returns itself."""
        data = await self.get(f"/rxcui/{rxcui}/related.json", {"tty": "IN"})
        out: list[JSON] = []
        for group in (data.get("relatedGroup") or {}).get("conceptGroup") or []:
            if group.get("tty") == "IN":
                out.extend(group.get("conceptProperties") or [])
        return out

    async def find_by_name(self, name: str) -> list[str]:
        """RxCUIs whose RxNorm string matches `name` exactly or after RxNorm normalization (search=2).

        allsrc=1 also searches the other vocabularies RxNorm integrates, which is what resolves
        international names such as 'Salbutamol' or 'Acetylsalicylic acid' (checked live in Phase 5)."""
        data = await self.get("/rxcui.json", {"name": name, "search": "2", "allsrc": "1"})
        ids: list[str] = (data.get("idGroup") or {}).get("rxnormId") or []
        return ids
