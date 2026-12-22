import hashlib
import json
from datetime import date
from pathlib import Path

import httpx
import pytest

pytest.importorskip("psycopg")
pytest.importorskip("fastapi")
import psycopg
from fastapi.testclient import TestClient

from test_business_api import pg, auth, url
from voiceresolve.business.api import create_app
from voiceresolve.business.database import Database, migrate, set_scope
from voiceresolve.business.policies.contracts import PolicyManifest, PolicyDocument, chunks
from voiceresolve.business.policies.embedding import EmbeddingIdentity, EmbeddingError, OllamaEmbedder
from voiceresolve.business.policies.index import ingest
from voiceresolve.business.policies.retrieval import tokens, rewrite, bm25
from voiceresolve.business.policies.benchmark import run_benchmark
from voiceresolve.business.service import BusinessService
from voiceresolve.config import Settings

POLICIES = Path(__file__).resolve().parents[1] / "config/policies"


class FakeEmbedder:
    """Deterministic hashed lexical features; no semantic quality claims."""
    def __init__(self, digest="test-index-1"):
        self.digest = digest

    def identity(self):
        return EmbeddingIdentity("fixture-embed", self.digest)

    def embed(self, texts, *, query, identity):
        assert identity == self.identity()
        output = []
        for text in texts:
            vector = [0.0] * 256
            for word in tokens(text) or ["empty"]:
                slot = int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % len(vector)
                vector[slot] += 1
            output.append(vector)
        return output


@pytest.fixture(scope="module")
def indexed(pg):
    admin, runtime, _ = pg
    embedder = FakeEmbedder()
    migrate(admin)
    first = ingest(admin, PolicyManifest.load(POLICIES / "commerce.json"), embedder)
    second = ingest(admin, PolicyManifest.load(POLICIES / "fintech.json"), embedder)
    assert first["documents_added"] == 11
    assert second["documents_added"] == 6
    assert first["embeddings_added"] == 11
    return embedder


@pytest.fixture
def policy_client(pg, indexed):
    with TestClient(create_app(Database(pg[1]), policy_embedder=indexed)) as client:
        yield client


def search(client, pg, query, *, tenant="commerce", principal="customer-1", **options):
    return client.post(url(tenant, "policies/search"), headers=auth(pg, tenant, principal),
                       json={"query": query, "as_of": "2026-12-22", **options})


def test_chunk_source_spans_and_rewrite():
    raw = PolicyManifest.load(POLICIES / "commerce.json").documents[0]
    text = "Refund policy " * 140
    section = raw.sections[0].model_copy(update={"text": text})
    document = raw.model_copy(update={"sections": (section,)})
    segments = chunks(document, size=200, overlap=30)
    assert len(segments) > 1
    assert all(c.content == text[c.start_offset:c.end_offset] and len(c.content) <= 200 for c in segments)
    assert segments[0].start_offset == 0 and segments[-1].end_offset == len(text)
    assert all(b.start_offset < a.end_offset for a, b in zip(segments, segments[1:]))
    assert tokens("रिफंड की स्थिति") == ["रिफंड", "स्थिति"]
    rewritten, _ = rewrite("रिफंड कब?")
    assert "refund" in rewritten
    assert bm25(["refund"], [["refund", "refund"], ["order"]])[0] > 0


def test_index_idempotence_and_version_immutability(pg, indexed):
    admin = pg[0]
    manifest = PolicyManifest.load(POLICIES / "commerce.json")
    result = ingest(admin, manifest, indexed)
    assert result["documents_added"] == result["embeddings_added"] == 0
    assert result["documents_existing"] == 11
    raw = manifest.documents[0]
    altered = raw.model_copy(update={"title": "Different version title"})
    with pytest.raises(ValueError, match="immutable"):
        ingest(admin, manifest.model_copy(update={"documents": (altered,)}), indexed)
    altered_audience = raw.model_copy(update={"version": 99, "audience": "staff"})
    with pytest.raises(ValueError, match="immutable"):
        ingest(admin, manifest.model_copy(update={"documents": (altered_audience,)}), indexed)


def test_database_rls_filters_policy_and_vector_rows(pg, indexed):
    with psycopg.connect(pg[1]) as conn:
        assert conn.execute("SELECT count(*) FROM voice_business.policy_documents").fetchone()[0] == 0
        set_scope(conn, "commerce")
        assert conn.execute("SELECT count(*) FROM voice_business.policy_documents").fetchone()[0] == 0
        set_scope(conn, "commerce", "customer", "CUST-001", "customer-1")
        for table in ("policy_documents", "policy_chunks", "policy_embeddings"):
            rows = conn.execute(f"SELECT DISTINCT tenant_id,document_id FROM voice_business.{table}").fetchall()
            assert rows and all(tenant == "commerce" and doc != "staff-refund-en" for tenant, doc in rows)
        set_scope(conn, "commerce", "support_agent", "", "agent")
        assert conn.execute("SELECT count(*) FROM voice_business.policy_chunks WHERE document_id='staff-refund-en'").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            conn.execute("UPDATE voice_business.policy_documents SET title='bad'")
        conn.rollback()


def test_api_scope_metadata_version_and_exact_citation(policy_client, pg):
    query = "Return eligibility for delivered products"
    result = search(policy_client, pg, query, locale="en", category="refund", limit=3, max_hops=1)
    assert result.status_code == 200
    citations = result.json()["citations"]
    latest = next(c for c in citations if c["document_id"] == "returns-en")
    assert latest["version"] == 2 and "7 calendar days" in latest["excerpt"]
    assert all(c["locale"] == "en" and c["category"] == "refund" and c["audience"] == "customer"
               for c in citations)
    old = search(policy_client, pg, query, locale="en", category="refund", as_of="2024-12-01").json()
    assert old["citations"][0]["version"] == 1
    assert "14 calendar days" in old["citations"][0]["excerpt"]
    source = PolicyManifest.load(POLICIES / "commerce.json")
    document = next(d for d in source.documents if d.document_id == latest["document_id"] and d.version == latest["version"])
    section = next(s for s in document.sections if s.section_id == latest["section_id"])
    assert latest["excerpt"] == section.text[latest["start_offset"]:latest["end_offset"]]
    assert policy_client.post(url("fintech","policies/search"), headers=auth(pg), json={"query":query}).status_code == 401


def test_multihop_is_bounded_and_returns_hop_provenance(policy_client, pg):
    query = "Return eligibility"
    one = search(policy_client, pg, query, locale="en", category="refund", limit=3,max_hops=1).json()
    two = search(policy_client, pg, query, locale="en", category="refund", limit=3,max_hops=2).json()
    assert one["hops_used"] == 1
    assert two["hops_used"] == 2
    assert len(two["citations"]) <= 3
    linked = next(c for c in two["citations"] if c["hop"] == 2)
    assert linked["document_id"] == "refund-processing-en"
    assert linked["via"] == "returns-en@2#eligibility:1"
    assert search(policy_client, pg, query, limit=1,max_hops=2).json()["hops_used"] == 1
    assert search(policy_client, pg, query, max_hops=3).status_code == 422


def test_missing_staff_and_other_tenant_evidence(policy_client, pg):
    hidden = search(policy_client, pg, "BLUE-742 internal staff routing marker", locale="en", category="refund")
    assert hidden.json()["status"] == "escalate" and hidden.json()["citations"] == []
    staff = search(policy_client, pg, "BLUE-742 internal staff routing marker", principal="agent",
                   locale="en", category="refund").json()
    assert any(c["document_id"] == "staff-refund-en" for c in staff["citations"])
    missing = search(policy_client, pg, "Lunar astronaut insurance coverage", locale="en").json()
    assert missing["status"] == "escalate" and missing["citations"] == []
    fintech = search(policy_client, pg, "shipment delivery tracking", tenant="fintech",
                     category="delivery").json()
    assert fintech["status"] == "escalate" and fintech["eligible_chunks"] == 0


def test_reference_does_not_bypass_audience_or_category(pg, indexed, policy_client):
    manifest = PolicyManifest.model_validate({
        "tenant_id":"commerce","documents":[{
            "document_id":"test-public","version":1,"title":"Public unique zebrafish information",
            "source":"Synthetic security test","locale":"en","category":"security-test","audience":"customer",
            "effective_from":"2020-01-01","sections":[{"section_id":"main","heading":"zebrafish public scope",
                "text":"Zebrafish handling guidance.", "references":[
                    {"document_id":"staff-refund-en","section_id":"staff-routing"},
                    {"document_id":"debit-en","section_id":"failed-debit"}]}]}]})
    ingest(pg[0], manifest, indexed)
    result = search(policy_client, pg, "zebrafish handling guidance", locale="en", category="security-test").json()
    assert result["hops_used"] == 1
    assert [c["document_id"] for c in result["citations"]] == ["test-public"]


def test_incomplete_model_revision_fails_closed(pg, indexed):
    with TestClient(create_app(Database(pg[1]), policy_embedder=FakeEmbedder("other-revision"))) as client:
        result = search(client, pg, "refund eligibility", category="refund")
        assert result.status_code == 409 and result.json() == {"error":"policy_index_not_ready"}
    # The same source can be indexed with another model revision without changing policy content.
    manifest = PolicyManifest.load(POLICIES / "fintech.json")
    result = ingest(pg[0], manifest, FakeEmbedder("alternate"))
    assert result["documents_added"] == 0 and result["embeddings_added"] == 6


def test_benchmark_compares_same_labeled_queries(pg, indexed, tmp_path):
    credentials = tmp_path / "credentials.json"
    credentials.write_text(json.dumps({"credentials":[{"tenant_id":t,"principal_id":p,"token":token}
                                                       for (t,p),token in pg[2].items()]}))
    report = run_benchmark(BusinessService(Database(pg[1])), indexed, POLICIES / "retrieval-benchmark.json",
                           credentials, as_of=date(2026,12,22))
    assert report["cases"] == 12 and len(report["results"]) == 24
    assert report["summary"]["hybrid"]["missing_evidence_abstention_rate"] == 1
    assert report["summary"]["hybrid"]["recall_at_k"] >= .8


def test_ollama_embedding_model_identity_and_prefix(monkeypatch):
    calls = []
    def handler(request):
        calls.append(request)
        if request.url.path == "/api/tags":
            return httpx.Response(200, json={"models":[{"name":"nomic-embed-text:v1.5","size":42,"digest":"abc"}]})
        body = json.loads(request.content)
        assert body["input"] == ["search_query: refund"] and body["truncate"] is False
        return httpx.Response(200, json={"embeddings":[[3,4]]})
    embedder = OllamaEmbedder(Settings(), "nomic-embed-text:v1.5")
    monkeypatch.setattr(embedder, "_client", lambda: httpx.Client(base_url="http://127.0.0.1:11434",
                                                                  transport=httpx.MockTransport(handler)))
    identity = embedder.identity()
    assert embedder.embed(["refund"], query=True, identity=identity)[0] == pytest.approx([.6,.8])
    with pytest.raises(EmbeddingError, match="changed"):
        embedder.embed(["refund"], query=True, identity=EmbeddingIdentity(identity.model, "other"))
    with pytest.raises(EmbeddingError, match="local"):
        OllamaEmbedder(Settings(), "model:cloud")
    assert any(request.url.path == "/api/embed" for request in calls)


def test_ingestion_rolls_back_and_expired_revision_does_not_resurface(pg, indexed, policy_client):
    doc = {"document_id":"expiry-policy","version":1,"title":"Expired special guarantee",
           "source":"Synthetic expiry test","locale":"en","category":"expiry-test","audience":"customer",
           "effective_from":"2020-01-01","sections":[{"section_id":"main","heading":"Special guarantee",
           "text":"Special guarantee for replacement parts."}]}
    first = PolicyManifest.model_validate({"tenant_id":"commerce","documents":[doc]})

    class BrokenEmbedder(FakeEmbedder):
        def embed(self, texts, *, query, identity):
            raise EmbeddingError("simulated indexing failure")

    with pytest.raises(EmbeddingError, match="simulated"):
        ingest(pg[0], first, BrokenEmbedder())
    with psycopg.connect(pg[0]) as conn:
        assert conn.execute("SELECT count(*) FROM voice_business.policy_documents WHERE document_id='expiry-policy'").fetchone()[0] == 0
    second = {**doc, "version": 2, "effective_from":"2023-01-01", "effective_until":"2025-01-01"}
    ingest(pg[0], PolicyManifest.model_validate({"tenant_id":"commerce","documents":[doc,second]}), indexed)
    expired = search(policy_client, pg, "Special guarantee replacement parts", category="expiry-test").json()
    assert expired["status"] == "escalate" and expired["eligible_chunks"] == 0
