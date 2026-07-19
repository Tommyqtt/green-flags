from types import SimpleNamespace

import pytest

from greenflags.schemas import EvidenceChunk, RetrievalResult
from greenflags.storage import qdrant_client


@pytest.mark.asyncio
async def test_search_topic_evidence_applies_topic_filter(monkeypatch):
    calls = {}

    class FakeQdrant:
        async def query_points(self, **kwargs):
            calls.update(kwargs)
            return SimpleNamespace(
                points=[
                    SimpleNamespace(
                        id="point-1",
                        score=0.91,
                        payload={
                            "chunk_id": "chunk-1",
                            "text": "银行流水材料被反复提到",
                            "source_type": "ugc",
                            "platform": "xhs",
                            "topic_id": "topic-1",
                            "run_id": "run-1",
                        },
                    )
                ]
            )

    monkeypatch.setattr(qdrant_client, "get_qdrant", lambda: FakeQdrant())

    results = await qdrant_client.search_topic_evidence([0.1, 0.2], topic_id="topic-1")

    assert results == [
        RetrievalResult(
            chunk_id="chunk-1",
            score=0.91,
            text="银行流水材料被反复提到",
            source_type="ugc",
            platform="xhs",
            topic_id="topic-1",
            run_id="run-1",
        )
    ]
    assert calls["collection_name"] == qdrant_client.UGC_CHUNKS_COLLECTION
    assert calls["query_filter"] is not None


@pytest.mark.asyncio
async def test_upsert_evidence_chunks_routes_ugc_and_web(monkeypatch):
    ensured: list[str] = []
    upserts: list[tuple[str, list[tuple[str, dict, list[float]]]]] = []

    async def fake_ensure(collection_name: str) -> None:
        ensured.append(collection_name)

    async def fake_upsert(collection_name: str, items: list[tuple[str, dict, list[float]]]) -> None:
        upserts.append((collection_name, items))

    monkeypatch.setattr(qdrant_client, "ensure_named_collection", fake_ensure)
    monkeypatch.setattr(qdrant_client, "_upsert_payload_models", fake_upsert)

    chunks = [
        EvidenceChunk(chunk_id="ugc-1", text="避雷评论", source_type="ugc", topic_id="topic-1"),
        EvidenceChunk(
            chunk_id="web-1",
            text="官方材料要求",
            source_type="official_web",
            topic_id="topic-1",
        ),
    ]

    await qdrant_client.upsert_evidence_chunks(chunks, [[0.1], [0.2]])

    assert qdrant_client.UGC_CHUNKS_COLLECTION in ensured
    assert qdrant_client.WEB_CHUNKS_COLLECTION in ensured
    assert {collection for collection, _items in upserts} == {
        qdrant_client.UGC_CHUNKS_COLLECTION,
        qdrant_client.WEB_CHUNKS_COLLECTION,
    }


@pytest.mark.asyncio
async def test_named_collections_create_topic_payload_index_only(monkeypatch):
    calls: list[tuple[str, str]] = []

    class FakeQdrant:
        async def get_collections(self):
            return SimpleNamespace(collections=[])

        async def create_collection(self, **_kwargs):
            return None

        async def create_payload_index(self, *, collection_name, field_name, **_kwargs):
            calls.append((collection_name, field_name))

    monkeypatch.setattr(qdrant_client, "get_qdrant", lambda: FakeQdrant())
    await qdrant_client.ensure_named_collection(qdrant_client.UGC_CHUNKS_COLLECTION)
    assert calls == [(qdrant_client.UGC_CHUNKS_COLLECTION, "topic_id")]
