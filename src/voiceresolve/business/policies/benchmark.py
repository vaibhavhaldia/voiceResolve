"""Independent labeled development queries for a matched dense/hybrid comparison."""

from datetime import date, datetime, timezone
import hashlib
import json
from pathlib import Path
from statistics import mean
from time import perf_counter

from pydantic import Field

from ..service import BusinessService
from ..provider_access import ProviderGate, MeteredEmbedder
from .contracts import PolicyModel, Slug, Locale
from .embedding import Embedder, EmbeddingError
from .retrieval import retrieve


class BenchmarkCase(PolicyModel):
    case_id: Slug
    tenant_id: Slug
    principal_id: Slug
    query: str = Field(min_length=1, max_length=500)
    locale: Locale | None = None
    category: Slug | None = None
    expected_citations: tuple[str, ...]


class Benchmark(PolicyModel):
    schema_version: int
    split: str
    cases: tuple[BenchmarkCase, ...] = Field(min_length=1, max_length=100)


def run_benchmark(service: BusinessService, embedder: Embedder, path: Path, credentials: Path, *,
                  limit: int = 3, as_of: date | None = None) -> dict:
    as_of = as_of or datetime.now(timezone.utc).date()
    raw = path.read_bytes()
    benchmark = Benchmark.model_validate_json(raw)
    identity = None
    if benchmark.schema_version != 1 or benchmark.split != "dev" or len({c.case_id for c in benchmark.cases}) != len(benchmark.cases):
        raise ValueError("Invalid development benchmark")
    keys = {(record["tenant_id"], record["principal_id"]): record["token"]
            for record in json.loads(credentials.read_text(encoding="utf-8"))["credentials"]}
    results = []
    for case in benchmark.cases:
        token = keys.get((case.tenant_id, case.principal_id))
        if not token:
            raise ValueError("Benchmark credentials missing a tenant/principal")
        expected = set(case.expected_citations)
        for mode in ("dense", "hybrid"):
            started = perf_counter()
            with service.authenticated(case.tenant_id, token) as repo:
                gate = ProviderGate(lambda: service.authenticated(case.tenant_id, token))
                response = retrieve(repo, MeteredEmbedder(gate, embedder), case.query, locale=case.locale, category=case.category,
                                    as_of=as_of, limit=limit, mode=mode)
            if identity is None:
                from .embedding import EmbeddingIdentity
                identity = EmbeddingIdentity(response["model"], response["model_digest"])
            if response["model_digest"] != identity.digest or response["model"] != identity.model:
                raise EmbeddingError("Embedding model changed during benchmark")
            ids = [citation["citation_id"] for citation in response["citations"]]
            hits = expected.intersection(ids)
            first = next((index for index, id in enumerate(ids, 1) if id in expected), None)
            results.append({"case_id": case.case_id, "tenant_id": case.tenant_id, "locale": case.locale,
                            "mode": mode, "expected": list(case.expected_citations), "returned": ids,
                            "status": response["status"], "hops_used": response["hops_used"],
                            "rewritten_query": response["rewritten_query"], "eligible_chunks": response["eligible_chunks"],
                            "citation_precision": len(hits) / len(ids) if expected and ids else (0 if expected else None),
                            "recall": len(hits) / len(expected) if expected else None,
                            "reciprocal_rank": (1 / first if first else 0) if expected else None,
                            "abstained_when_missing": response["status"] == "escalate" if not expected else None,
                            "elapsed_ms": (perf_counter() - started) * 1000})
    summary = {}
    for mode in ("dense", "hybrid"):
        rows = [r for r in results if r["mode"] == mode]
        def average(key):
            values = [r[key] for r in rows if r[key] is not None]
            return mean(values) if values else None
        summary[mode] = {"recall_at_k": average("recall"), "mrr": average("reciprocal_rank"),
                         "missing_evidence_abstention_rate": average("abstained_when_missing"),
                         "labeled_citation_precision": average("citation_precision"),
                         "mean_latency_ms": average("elapsed_ms"),
                         "positive_cases": sum(bool(r["expected"]) for r in rows),
                         "no_evidence_cases": sum(not r["expected"] for r in rows)}
    return {"schema_version": 1, "split": benchmark.split, "as_of": str(as_of),
            "benchmark_sha256": hashlib.sha256(raw).hexdigest(),
            "model": identity.model, "model_digest": identity.digest, "k": limit,
            "cases": len(benchmark.cases), "summary": summary, "results": results}
