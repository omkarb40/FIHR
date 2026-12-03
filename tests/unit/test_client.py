"""FhirClient against httpx.MockTransport: paging, truncation, retries, cache, and refused queries."""

from __future__ import annotations

import copy

import httpx
import pytest

from fhir_agent.fhir.client import (
    FhirClient,
    FhirError,
    ForbiddenQuery,
    parse_reference,
    validate_id,
    validate_params,
)

BASE = "http://localhost:8080/fhir"
pytestmark = pytest.mark.anyio


class Recorder:
    """MockTransport handler that records requests and replies from a routing function."""

    def __init__(self, route):
        self.route = route
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.route(request)


def client(route, **kw) -> tuple[FhirClient, Recorder]:
    rec = Recorder(route)
    return FhirClient(BASE, transport=httpx.MockTransport(rec), backoff=0, **kw), rec


# -- validation (no network) ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "params",
    [
        {"_count": "99999"},
        {"_revinclude": "Observation:encounter"},
        {"_include": "Encounter:subject"},
        {"_has:Observation:patient:code": "x"},
        {"_getpages": "abc"},
        {"_type": "Patient"},
        {"_filter": "x"},
        {"subject.name": "Smith"},  # chaining into another resource
        {"Patient": "x"},
        {"patient": 5},
    ],
)
def test_forbidden_params(params):
    with pytest.raises(ForbiddenQuery):
        validate_params(params)


def test_allowed_params():
    out = validate_params({"patient": "Patient/a", "_sort": "-date", "code:text": "x", "date": ["ge2020", "lt2021"]})
    assert ("date", "lt2021") in out and ("_sort", "-date") in out


@pytest.mark.parametrize(
    "bad", ["../Patient", "a?b", "", "a b", "x" * 65, "id/../../x", "$everything", "a%2Fb", "a&_count=1"]
)
def test_invalid_ids(bad):
    with pytest.raises(ForbiddenQuery):
        validate_id(bad)


def test_reference_parsing():
    assert parse_reference("Encounter/abc-1") == ("Encounter", "abc-1")
    for bad in (
        "Encounter",
        "Encounter/a/b",
        "http://x/Encounter/a",
        "#c",
        "encounter/a",
        "Patient/$everything",
    ):
        with pytest.raises(ForbiddenQuery):
            parse_reference(bad)


async def test_forbidden_query_sends_nothing():
    c, rec = client(lambda r: httpx.Response(200, json={"resourceType": "Bundle"}))
    with pytest.raises(ForbiddenQuery):
        await c.search("Observation", {"_revinclude": "x"})
    with pytest.raises(ForbiddenQuery):
        await c.read("Patient", "../Patient")
    with pytest.raises(ForbiddenQuery):
        await c.search("Patient/$everything", {})
    assert rec.requests == []


# -- paging and truncation -----------------------------------------------------------------------------


def paged(fx, *, page2_next: bool = False):
    p1, p2 = fx("search_encounters_page1"), copy.deepcopy(fx("search_encounters_page2"))
    if not page2_next:
        p2["link"] = [lk for lk in p2["link"] if lk["relation"] != "next"]

    def route(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=p2 if "_getpages" in str(req.url) else p1)

    return route


async def test_follows_next_links(fx):
    c, rec = client(paged(fx), page_size=3)
    res = await c.search("Encounter", {"patient": "Patient/x", "_sort": "-date"})
    assert len(res.resources) == 6 and res.pages == 2 and not res.truncated
    first = rec.requests[0].url
    assert first.params["_count"] == "3" and first.params["patient"] == "Patient/x"
    assert rec.requests[0].headers["Cache-Control"] == "no-cache"


async def test_truncates_and_stops(fx):
    c, rec = client(paged(fx, page2_next=True), page_size=3)
    res = await c.search("Encounter", {"patient": "Patient/x"}, max_results=4)
    assert len(res.resources) == 4 and res.truncated
    assert len(rec.requests) == 2  # never asked for a third page


async def test_truncation_detected_within_one_page(fx):
    c, rec = client(paged(fx), page_size=200)
    res = await c.search("Encounter", {"patient": "Patient/x"}, max_results=2)
    assert len(res.resources) == 2 and res.truncated
    assert rec.requests[0].url.params["_count"] == "3"  # max_results + 1


async def test_refuses_foreign_next_link(fx):
    p1 = copy.deepcopy(fx("search_encounters_page1"))
    for lk in p1["link"]:
        if lk["relation"] == "next":
            lk["url"] = "http://evil.example/fhir?_getpages=x"
    c, rec = client(lambda r: httpx.Response(200, json=p1), page_size=3)
    with pytest.raises(FhirError, match="outside"):
        await c.search("Encounter", {"patient": "Patient/x"})
    assert len(rec.requests) == 1


async def test_ignores_include_entries_and_collects_outcomes(fx):
    p1 = copy.deepcopy(fx("search_encounters_page1"))
    p1["link"] = [lk for lk in p1["link"] if lk["relation"] != "next"]
    p1["entry"].append({"search": {"mode": "include"}, "resource": {"resourceType": "Organization", "id": "o"}})
    p1["entry"].append(
        {
            "search": {"mode": "outcome"},
            "resource": {"resourceType": "OperationOutcome", "issue": [{"diagnostics": "partial result"}]},
        }
    )
    c, _ = client(lambda r: httpx.Response(200, json=p1))
    res = await c.search("Encounter", {"patient": "Patient/x"})
    assert [r["resourceType"] for r in res.resources] == ["Encounter"] * 3
    assert res.warnings == ["partial result"]


# -- retries ---------------------------------------------------------------------------------------------


async def test_retries_transient_then_succeeds(fx):
    patient = fx("patient_alive")
    replies = [
        httpx.Response(503),
        httpx.Response(429, headers={"Retry-After": "0"}),
        httpx.Response(200, json=patient),
    ]
    c, rec = client(lambda r: replies.pop(0))
    assert (await c.read("Patient", patient["id"]))["id"] == patient["id"]
    assert len(rec.requests) == 3 and c.stats.retries == 2


async def test_does_not_retry_500():
    c, rec = client(lambda r: httpx.Response(500, json={"resourceType": "OperationOutcome", "issue": []}))
    with pytest.raises(FhirError):
        await c.read("Patient", "p1")
    assert len(rec.requests) == 1


async def test_gives_up_after_max_retries():
    def boom(req):
        raise httpx.ConnectError("refused", request=req)

    c, rec = client(boom, max_retries=2)
    with pytest.raises(FhirError, match="3 attempts"):
        await c.read("Patient", "p1")
    assert len(rec.requests) == 3


# -- reads and cache -----------------------------------------------------------------------------------


async def test_read_missing_returns_none():
    c, _ = client(lambda r: httpx.Response(404, json={"resourceType": "OperationOutcome"}))
    assert await c.read("Patient", "nope") is None


async def test_read_rejects_mismatched_resource(fx):
    c, _ = client(lambda r: httpx.Response(200, json=fx("patient_alive")))
    with pytest.raises(FhirError, match="returned"):
        await c.read("Patient", "some-other-id")


async def test_shared_resources_cached_patient_data_not(fx):
    med, patient = fx("medication"), fx("patient_alive")

    def route(req: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=med if "/Medication/" in str(req.url) else patient)

    c, rec = client(route)
    await c.read("Medication", med["id"])
    await c.read_ref(f"Medication/{med['id']}")
    await c.read("Patient", patient["id"])
    await c.read("Patient", patient["id"])
    assert len(rec.requests) == 3
    assert c.stats.cache_hits == 1


async def test_fresh_false_omits_no_cache(fx):
    c, rec = client(lambda r: httpx.Response(200, json=fx("patient_alive")), fresh=False)
    await c.read("Patient", fx("patient_alive")["id"])
    assert "Cache-Control" not in rec.requests[0].headers
