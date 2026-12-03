"""Async, read-only FHIR R4 client for the HAPI server.

Design rules (DECISIONS.md D-017, D-018; evidence in FHIR_SURPRISES.md):

* Read and search only. No create/update/delete, no `$operations`, no transactions.
* The client chooses the page size; callers cannot pass `_count`. `_count` is unbounded on HAPI (S-010).
* No `_include`, `_revinclude` (silently truncated at 1,000, S-009), `_has`, chaining, `_type`,
  `_filter`, `_query` or `_getpages` from callers. Only an allowlist of `_`-parameters gets through.
* Resource types and ids are validated against strict patterns before they are put in a URL, so an id
  like `../Patient` or `x?_count=99999` never reaches the server.
* `next` links are followed only if they point back at the configured base URL.
* Every search stops at `max_results` and reports `truncated=True` if more existed.
* Requests send `Cache-Control: no-cache` by default: HAPI otherwise serves 60 s-old search results (S-007).
* Transient failures (connect errors, timeouts, 429, 502, 503, 504) are retried with exponential backoff,
  honouring `Retry-After`. Other errors raise immediately.
* Shared, non-patient resources (Organization, Practitioner, Location, PractitionerRole, Medication) are
  cached in-process with a TTL: they are referenced from thousands of patient resources.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx

JSON = dict[str, Any]

RESOURCE_TYPE = re.compile(r"^[A-Z][A-Za-z]{1,63}$")
# FHIR R4 id: [A-Za-z0-9\-\.]{1,64}
RESOURCE_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
# Search parameter name with an optional modifier, e.g. `clinical-status`, `code:text`. No `.` (chaining).
PARAM_NAME = re.compile(r"^[a-z][a-z0-9\-]*(:[a-z\-]+)?$")
ALLOWED_UNDERSCORE_PARAMS = frozenset({"_sort", "_elements", "_id"})

SHARED_TYPES = frozenset({"Organization", "Practitioner", "Location", "PractitionerRole", "Medication"})
RETRY_STATUSES = frozenset({429, 502, 503, 504})


class FhirError(Exception):
    """The FHIR server returned an error, or a response could not be used."""


class ForbiddenQuery(FhirError):
    """A request the client refuses to send (D-017)."""


@dataclass
class SearchResult:
    resources: list[JSON]
    truncated: bool
    pages: int
    warnings: list[str] = field(default_factory=list)


@dataclass
class ClientStats:
    requests: int = 0
    retries: int = 0
    cache_hits: int = 0
    cache_misses: int = 0


def validate_type(rtype: str) -> str:
    if not RESOURCE_TYPE.match(rtype):
        raise ForbiddenQuery(f"invalid resource type: {rtype!r}")
    return rtype


def validate_id(rid: str) -> str:
    if not isinstance(rid, str) or not RESOURCE_ID.match(rid):
        raise ForbiddenQuery(f"invalid resource id: {rid!r}")
    return rid


def parse_reference(ref: str) -> tuple[str, str]:
    """`Type/id` -> (Type, id). Rejects absolute URLs, conditional and contained references."""
    parts = ref.split("/") if isinstance(ref, str) else []
    if len(parts) != 2:
        raise ForbiddenQuery(f"not a relative Type/id reference: {ref!r}")
    return validate_type(parts[0]), validate_id(parts[1])


def validate_params(params: Mapping[str, str | Sequence[str]]) -> list[tuple[str, str]]:
    out: list[tuple[str, str]] = []
    for name, value in params.items():
        if name.startswith("_"):
            if name not in ALLOWED_UNDERSCORE_PARAMS:
                raise ForbiddenQuery(f"search parameter not allowed: {name}")
        elif not PARAM_NAME.match(name):
            raise ForbiddenQuery(f"invalid search parameter name: {name!r}")
        if isinstance(value, str):
            values: list[object] = [value]
        elif isinstance(value, (list, tuple)):
            values = list(value)
        else:
            raise ForbiddenQuery(f"search parameter {name} must be a string or list of strings")
        for v in values:
            if not isinstance(v, str):
                raise ForbiddenQuery(f"search parameter {name} must be a string, got {type(v).__name__}")
            out.append((name, v))
    return out


class _TTLCache:
    def __init__(self, maxsize: int, ttl: float) -> None:
        self.maxsize, self.ttl = maxsize, ttl
        self._data: OrderedDict[str, tuple[float, JSON]] = OrderedDict()

    def get(self, key: str) -> JSON | None:
        item = self._data.get(key)
        if item is None:
            return None
        stored, value = item
        if time.monotonic() - stored > self.ttl:
            del self._data[key]
            return None
        self._data.move_to_end(key)
        return value

    def put(self, key: str, value: JSON) -> None:
        self._data[key] = (time.monotonic(), value)
        self._data.move_to_end(key)
        while len(self._data) > self.maxsize:
            self._data.popitem(last=False)

    def __len__(self) -> int:
        return len(self._data)


class FhirClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 30.0,
        max_retries: int = 3,
        backoff: float = 0.5,
        page_size: int = 200,
        fresh: bool = True,
        shared_cache_size: int = 4096,
        shared_cache_ttl: float = 3600.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if not 1 <= page_size <= 1000:
            raise ValueError("page_size must be between 1 and 1000")
        self.base_url = base_url.rstrip("/")
        self.max_retries = max_retries
        self.backoff = backoff
        self.page_size = page_size
        self.stats = ClientStats()
        self._cache = _TTLCache(shared_cache_size, shared_cache_ttl)
        headers = {"Accept": "application/fhir+json"}
        if fresh:
            headers["Cache-Control"] = "no-cache"
        self._http = httpx.AsyncClient(timeout=timeout, headers=headers, transport=transport)

    async def __aenter__(self) -> FhirClient:
        return self

    async def __aexit__(self, *exc: object) -> None:
        await self.aclose()

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- transport -----------------------------------------------------------------------------------
    async def _get(self, url: str, params: list[tuple[str, str]] | None = None) -> httpx.Response:
        attempt = 0
        while True:
            self.stats.requests += 1
            try:
                resp = await self._http.get(url, params=tuple(params) if params else None)
            except httpx.TransportError as exc:
                if attempt >= self.max_retries:
                    raise FhirError(f"GET {url} failed after {attempt + 1} attempts: {exc!r}") from exc
                await self._sleep(attempt, None)
                attempt += 1
                self.stats.retries += 1
                continue
            if resp.status_code in RETRY_STATUSES and attempt < self.max_retries:
                await self._sleep(attempt, resp.headers.get("Retry-After"))
                attempt += 1
                self.stats.retries += 1
                continue
            return resp

    async def _sleep(self, attempt: int, retry_after: str | None) -> None:
        delay = self.backoff * (2**attempt)
        if retry_after:
            with contextlib.suppress(ValueError):  # Retry-After may also be an HTTP date; ignore that form
                delay = max(delay, float(retry_after))
        await asyncio.sleep(min(delay, 30.0))

    def _check_next(self, url: str) -> str:
        base, nxt = urlsplit(self.base_url), urlsplit(url)
        same = (nxt.scheme, nxt.netloc) == (base.scheme, base.netloc) and nxt.path.rstrip("/").startswith(
            base.path.rstrip("/")
        )
        if not same:
            raise FhirError(f"refusing to follow next link outside {self.base_url}: {url}")
        return url

    @staticmethod
    def _json(resp: httpx.Response) -> JSON:
        try:
            body = resp.json()
        except ValueError as exc:
            raise FhirError(f"non-JSON response ({resp.status_code}) from {resp.request.url}") from exc
        if not isinstance(body, dict):
            raise FhirError(f"unexpected JSON from {resp.request.url}")
        return body

    @staticmethod
    def _outcome(body: JSON) -> str:
        if body.get("resourceType") == "OperationOutcome":
            return "; ".join(i.get("diagnostics", "") for i in body.get("issue", []))
        return ""

    # -- reads ---------------------------------------------------------------------------------------
    async def read(self, rtype: str, rid: str) -> JSON | None:
        """Read one resource. Returns None if it does not exist (404) or was deleted (410)."""
        key = f"{validate_type(rtype)}/{validate_id(rid)}"
        if rtype in SHARED_TYPES:
            cached = self._cache.get(key)
            if cached is not None:
                self.stats.cache_hits += 1
                return cached
            self.stats.cache_misses += 1
        resp = await self._get(f"{self.base_url}/{key}")
        if resp.status_code in (404, 410):
            return None
        if resp.status_code != 200:
            raise FhirError(f"read {key}: HTTP {resp.status_code} {self._outcome(self._json(resp))}")
        body = self._json(resp)
        if body.get("resourceType") != rtype or body.get("id") != rid:
            raise FhirError(f"read {key} returned {body.get('resourceType')}/{body.get('id')}")
        if rtype in SHARED_TYPES:
            self._cache.put(key, body)
        return body

    async def read_ref(self, ref: str) -> JSON | None:
        rtype, rid = parse_reference(ref)
        return await self.read(rtype, rid)

    # -- searches ------------------------------------------------------------------------------------
    async def search(
        self, rtype: str, params: Mapping[str, str | Sequence[str]], *, max_results: int = 1000
    ) -> SearchResult:
        if max_results < 1:
            raise ValueError("max_results must be >= 1")
        query = validate_params(params)
        page_size = min(self.page_size, max_results + 1)  # +1 lets us detect truncation on one page
        query.append(("_count", str(page_size)))
        url: str | None = f"{self.base_url}/{validate_type(rtype)}"
        out: list[JSON] = []
        warnings: list[str] = []
        pages = 0
        truncated = False
        first = True
        while url:
            resp = await self._get(url, query if first else None)
            first = False
            if resp.status_code != 200:
                raise FhirError(f"search {rtype}: HTTP {resp.status_code} {self._outcome(self._json(resp))}")
            bundle = self._json(resp)
            if bundle.get("resourceType") != "Bundle":
                raise FhirError(f"search {rtype} did not return a Bundle")
            pages += 1
            for entry in bundle.get("entry", []):
                res = entry.get("resource")
                mode = entry.get("search", {}).get("mode", "match")
                if not isinstance(res, dict):
                    continue
                if mode == "outcome" or res.get("resourceType") == "OperationOutcome":
                    warnings.append(self._outcome(res))
                    continue
                if mode != "match" or res.get("resourceType") != rtype:
                    continue
                if len(out) >= max_results:
                    truncated = True
                    break
                out.append(res)
            nxt = next((lk.get("url") for lk in bundle.get("link", []) if lk.get("relation") == "next"), None)
            if truncated:
                break
            if nxt and len(out) >= max_results:
                truncated = True
                break
            url = self._check_next(nxt) if nxt else None
        return SearchResult(resources=out, truncated=truncated, pages=pages, warnings=warnings)

    async def count(self, rtype: str, params: Mapping[str, str | Sequence[str]]) -> int:
        query = validate_params(params) + [("_summary", "count")]
        resp = await self._get(f"{self.base_url}/{validate_type(rtype)}", query)
        if resp.status_code != 200:
            raise FhirError(f"count {rtype}: HTTP {resp.status_code}")
        total = self._json(resp).get("total")
        if not isinstance(total, int):
            raise FhirError(f"count {rtype}: no total in response")
        return total
