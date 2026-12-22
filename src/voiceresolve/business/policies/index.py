"""Transactional policy ingestion and revision-bound embedding indexing."""

from psycopg.types.json import Jsonb

from ..database import connect, set_scope
from .contracts import PolicyManifest, chunks
from .embedding import Embedder, EmbeddingError, normalized_vectors


def ingest(admin_dsn: str, manifest: PolicyManifest, embedder: Embedder) -> dict:
    """Insert immutable source revisions and atomically populate their dense index."""
    identity = embedder.identity()
    counts = {"documents_added": 0, "documents_existing": 0, "chunks_added": 0, "embeddings_added": 0}
    with connect(admin_dsn) as conn:
        tenant = manifest.tenant_id
        set_scope(conn, tenant, "tenant_admin")
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("vr-policy:" + tenant,))
        if conn.execute("SELECT 1 FROM voice_business.tenants WHERE tenant_id=%s", (tenant,)).fetchone() is None:
            raise ValueError("Policy tenant does not exist")
        dimensions = None
        for doc in manifest.documents:
            history = conn.execute(
                """SELECT version,content_sha256,locale,category,audience
                   FROM voice_business.policy_documents WHERE tenant_id=%s AND document_id=%s""",
                (tenant, doc.document_id),
            ).fetchall()
            # Keep audience and locale stable across revisions so filtering cannot reveal a superseded revision.
            if any((row["locale"], row["category"], row["audience"]) !=
                   (doc.locale, doc.category, doc.audience) for row in history):
                raise ValueError("Policy locale, category and audience are immutable for a document ID")
            existing = next((row for row in history if row["version"] == doc.version), None)
            if existing and existing["content_sha256"] != doc.content_hash():
                raise ValueError("Policy document version is immutable; publish a new version")
            segments = chunks(doc)
            if existing:
                counts["documents_existing"] += 1
            else:
                conn.execute("""INSERT INTO voice_business.policy_documents
                    (tenant_id,document_id,version,title,source,locale,category,audience,effective_from,effective_until,content_sha256)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (tenant, doc.document_id, doc.version, doc.title, doc.source, doc.locale, doc.category,
                     doc.audience, doc.effective_from, doc.effective_until, doc.content_hash()))
                counts["documents_added"] += 1
                for chunk in segments:
                    conn.execute("""INSERT INTO voice_business.policy_chunks
                        (tenant_id,document_id,version,section_id,chunk_index,heading,content,start_offset,end_offset,references_json)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (tenant, doc.document_id, doc.version, chunk.section_id, chunk.chunk_index, chunk.heading,
                         chunk.content, chunk.start_offset, chunk.end_offset,
                         Jsonb([ref.model_dump() for ref in chunk.references])))
                counts["chunks_added"] += len(segments)
            indexed = conn.execute("""SELECT section_id,chunk_index,cardinality(embedding) AS dimensions
                FROM voice_business.policy_embeddings
                WHERE tenant_id=%s AND document_id=%s AND version=%s AND model=%s AND model_digest=%s""",
                (tenant, doc.document_id, doc.version, identity.model, identity.digest)).fetchall()
            seen = {(row["section_id"], row["chunk_index"]) for row in indexed}
            for row in indexed:
                if dimensions is not None and dimensions != row["dimensions"]:
                    raise EmbeddingError("Index embedding dimensions are inconsistent")
                dimensions = row["dimensions"]
            pending = [chunk for chunk in segments if (chunk.section_id, chunk.chunk_index) not in seen]
            for start in range(0, len(pending), 32):
                batch = pending[start:start + 32]
                texts = [f"{doc.title}\n{chunk.heading}\n{chunk.content}" for chunk in batch]
                vectors = normalized_vectors(embedder.embed(texts, query=False, identity=identity), len(batch))
                if dimensions is not None and dimensions != len(vectors[0]):
                    raise EmbeddingError("Embedding dimension differs from current index")
                dimensions = len(vectors[0])
                for chunk, vector in zip(batch, vectors, strict=True):
                    conn.execute("""INSERT INTO voice_business.policy_embeddings
                        (tenant_id,document_id,version,section_id,chunk_index,model,model_digest,embedding)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                        (tenant, doc.document_id, doc.version, chunk.section_id, chunk.chunk_index,
                         identity.model, identity.digest, vector))
                counts["embeddings_added"] += len(batch)
    return {"tenant_id": manifest.tenant_id, "model": identity.model, "model_digest": identity.digest,
            "dimensions": dimensions, **counts}
