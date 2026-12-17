from app.services import chroma_service
from app.services.chroma_service import ChromaService


class _FakeCollection:
    def __init__(self, stale: bool):
        self.stale = stale

    def query(self, **kwargs):
        if self.stale:
            raise RuntimeError("Error executing plan: Internal error: Error finding id")
        return {"documents": [["text"]], "metadatas": [[{"doc_id": "d1"}]], "distances": [[0.1]]}


def test_query_reopens_client_when_worker_added_chunks(monkeypatch):
    fresh = _FakeCollection(stale=False)
    reopened = []
    monkeypatch.setattr(chroma_service, "reset_chroma", lambda: reopened.append(True))
    monkeypatch.setattr(chroma_service, "get_documents_collection", lambda client: fresh)
    svc = ChromaService.__new__(ChromaService)
    svc.collection = _FakeCollection(stale=True)

    chunks = svc._query_chunks_sync("u1", [0.0], ["d1"], None, 5)

    assert reopened == [True]
    assert svc.collection is fresh
    assert chunks == [{"text": "text", "metadata": {"doc_id": "d1"}, "distance": 0.1}]
