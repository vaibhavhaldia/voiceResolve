"""Bounded dense/BM25 retrieval, deterministic rewrite, reranking and cited evidence."""

from collections import Counter
from datetime import date, datetime, timezone
import math
import unicodedata

import numpy as np

from ..service import BusinessError
from ...privacy import injection, redact
from .contracts import citation_id
from .embedding import Embedder, EmbeddingError, normalized_vectors

MAX_CORPUS = 2000
CANDIDATE_LIMIT = 20
STOP = set("""a an the is are was were to of for from in on at with by and or i my me you your
can could would should please tell what how when where which do does did any about get take will
policy policies information information regarding need want know it this that has have been be
का की के को में से पर है हैं था थी मेरा मेरी मुझे क्या कब कैसे कितना कितने कितनी बताएं बताओ
कर सकते सकता चाहिए लिए और या एक यह वह होगा होगी गया गई
ka ki ke ko mein me se par hai hain mera meri mujhe kya kab kaise kitna kitne batao bataiye
kar sakte chahiye aur ya ek yeh woh hoga hogi milega milegi""".split())
ALIASES = tuple(set(group.split()) for group in (
    "refund refunds reimbursement return वापसी रिफंड रिफ़ंड refunding wapas",
    "payment payments transaction transactions भुगतान पेमेंट लेनदेन bhugtan",
    "delivery delivered shipping shipment dispatch डिलीवरी वितरण shippment",
    "order orders ऑर्डर आर्डर आदेश",
    "cancel canceled cancelled cancellation रद्द कैंसल cancellation",
    "failed failure declined unsuccessful debit debited विफल असफल कट कटौती",
    "time timeline duration days day hours hour working business long समय अवधि दिन दिनों घंटे din",
    "fees fee charge charges cost शुल्क फीस चार्ज",
    "complaint grievance support escalation सहायता शिकायत सपोर्ट",
    "verification identity authentication verify सत्यापन पहचान",
    "eligibility eligible condition conditions पात्रता योग्य शर्तें",
    "evidence proof receipt reference document प्रमाण रसीद संदर्भ",
))
ALIAS_MAP = {token: group for group in ALIASES for token in group}


def tokens(text: str) -> list[str]:
    """Unicode letters, marks and numbers; punctuation acts as a separator."""
    current = []
    output = []
    for char in unicodedata.normalize("NFC", text.casefold()):
        if unicodedata.category(char)[0] in ("L", "M", "N"):
            current.append(char)
        elif current:
            output.append("".join(current))
            current = []
    if current:
        output.append("".join(current))
    return [token for token in output if token not in STOP]


def rewrite(query: str) -> tuple[str, list[set[str]]]:
    """Expand a bounded set of multilingual equivalents without model-generated instructions."""
    concepts = []
    for term in tokens(query):
        group = ALIAS_MAP.get(term, {term})
        if group not in concepts:
            concepts.append(group)
    expansions = sorted(set().union(*concepts) - set(tokens(query))) if concepts else []
    return " ".join([query.strip(), *expansions[:40]]).strip(), concepts


def bm25(query_terms: list[str], documents: list[list[str]]) -> list[float]:
    if not documents:
        return []
    counts = [Counter(words) for words in documents]
    lengths = [len(words) for words in documents]
    average = sum(lengths) / len(lengths) or 1
    frequencies = Counter(term for count in counts for term in count)
    weights = {term: math.log(1 + (len(counts) - frequencies[term] + .5) / (frequencies[term] + .5))
               for term in set(query_terms)}
    scores = []
    for count, length in zip(counts, lengths, strict=True):
        norm = 1.5 * (.25 + .75 * length / average)
        scores.append(sum(weight * count[term] * 2.5 / (count[term] + norm)
                          for term, weight in weights.items() if count[term]))
    return scores


def _citation(row, score: float, hop: int, via: str | None) -> dict:
    return {
        "citation_id": citation_id(row["document_id"], row["version"], row["section_id"], row["chunk_index"]),
        "document_id": row["document_id"], "version": row["version"], "section_id": row["section_id"],
        "chunk_index": row["chunk_index"], "title": row["title"], "heading": row["heading"],
        "source": row["source"], "locale": row["locale"], "category": row["category"], "audience": row["audience"],
        "effective_from": row["effective_from"], "effective_until": row["effective_until"],
        "start_offset": row["start_offset"], "end_offset": row["end_offset"],
        "excerpt": row["content"], "score": round(score, 6), "hop": hop, "via": via,
    }


def retrieve(repo, embedder: Embedder, query: str, *, locale: str | None = None, category: str | None = None,
             as_of: date | None = None, limit: int = 3, max_hops: int = 2, mode: str = "hybrid") -> dict:
    if not query.strip() or len(query) > 500 or type(limit) is not int or not 1 <= limit <= 8 or type(max_hops) is not int or max_hops not in (1, 2):
        raise BusinessError(400, "invalid_policy_query")
    if mode not in ("hybrid", "dense"):
        raise ValueError("Invalid retrieval mode")
    if not repo.policy.business_enabled:
        raise BusinessError(403, "business_disabled")
    if injection(query):
        raise BusinessError(400, "unsafe_instructions")
    query = redact(query)
    as_of = as_of or datetime.now(timezone.utc).date()
    rewritten, concepts = rewrite(query)
    identity = embedder.identity()
    rows = repo.policy_catalog(identity.model, identity.digest, locale=locale, category=category, as_of=as_of,
                               max_chunks=MAX_CORPUS)
    # Quarantine untrusted evidence before ranking, including linked second-hop sections.
    rows = [row for row in rows if not any(injection(row[key]) or redact(row[key]) != row[key]
                                           for key in ("title", "heading", "content", "source"))]
    result = {
        "status": "escalate", "reason": "no_relevant_policy", "mode": mode, "query": query,
        "rewritten_query": rewritten if mode == "hybrid" else query,
        "filters": {"locale": locale, "category": category, "as_of": as_of},
        "model": identity.model, "model_digest": identity.digest, "eligible_chunks": len(rows),
        "hops_used": 0, "citations": [],
    }
    if not rows or (mode == "hybrid" and not concepts):
        return result
    query_text = rewritten if mode == "hybrid" else query
    query_vector = normalized_vectors(embedder.embed([query_text], query=True, identity=identity), 1)[0]
    vectors = normalized_vectors([row["embedding"] for row in rows], len(rows))
    if len(vectors[0]) != len(query_vector):
        raise EmbeddingError("Policy index and query embedding dimensions differ")
    dense_scores = np.asarray(vectors, dtype=np.float64) @ np.asarray(query_vector, dtype=np.float64)
    dense_order = sorted(range(len(rows)), key=lambda i: (-dense_scores[i], i))
    if mode == "dense":
        result.update(status="evidence_found", reason=None, hops_used=1,
                      citations=[_citation(rows[i], float(dense_scores[i]), 1, None) for i in dense_order[:limit]])
        return result

    words = [tokens(f"{row['title']} {row['heading']} {row['content']}") for row in rows]
    lexical_scores = bm25(tokens(rewritten), words)
    lexical_order = sorted((i for i, score in enumerate(lexical_scores) if score > 0),
                           key=lambda i: (-lexical_scores[i], i))
    fusion = {}
    for order in (dense_order[:CANDIDATE_LIMIT], lexical_order[:CANDIDATE_LIMIT]):
        for rank, index in enumerate(order, 1):
            fusion[index] = fusion.get(index, 0.0) + 1 / (60 + rank)

    max_lexical = max(lexical_scores, default=0) or 1
    max_fusion = 2 / 61

    def rerank_score(i):
        term_set = set(words[i])
        matched = sum(bool(group & term_set) for group in concepts)
        coverage = matched / len(concepts)
        score = (.45 * coverage + .35 * max(0, float(dense_scores[i]))
                 + .15 * lexical_scores[i] / max_lexical + .05 * fusion.get(i, 0) / max_fusion)
        return score, matched, coverage

    scores = {i: rerank_score(i) for i in fusion}
    # Both lexical concepts and semantic similarity contribute to ranking; a minimum
    # concept match prevents an unrelated nearest vector from becoming evidence.
    ranked = sorted((i for i, (_, matched, coverage) in scores.items()
                     if matched >= min(2, len(concepts)) and coverage >= .5),
                    key=lambda i: (-scores[i][0], i))
    if not ranked:
        return result
    selected = [(i, scores[i][0], 1, None) for i in ranked[:limit]]
    if max_hops == 2 and limit > 1:
        seed = ranked[0]
        seed_row = rows[seed]
        via = citation_id(seed_row["document_id"], seed_row["version"], seed_row["section_id"], seed_row["chunk_index"])
        linked = []
        for reference in seed_row["references_json"][:4]:
            targets = [i for i, row in enumerate(rows) if row["document_id"] == reference["document_id"]
                       and row["section_id"] == reference["section_id"] and i != seed]
            if targets:
                candidate = max(targets, key=lambda i: (rerank_score(i)[0], -i))
                if candidate not in linked:
                    linked.append(candidate)
        # A scoped explicit reference supplies supporting evidence, but never
        # bypasses the metadata-filtered catalog or traverses another hop.
        for index in linked[:min(2, limit - 1)]:
            if index in {item[0] for item in selected}:
                continue
            if len(selected) == limit:
                removable = next((j for j in range(len(selected) - 1, 0, -1) if selected[j][2] == 1), None)
                if removable is None:
                    break
                selected.pop(removable)
            selected.append((index, rerank_score(index)[0], 2, via))
    result.update(status="evidence_found", reason=None, hops_used=max(hop for _, _, hop, _ in selected),
                  citations=[_citation(rows[i], score, hop, via) for i, score, hop, via in selected])
    return result
