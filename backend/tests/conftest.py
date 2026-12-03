import os
import tempfile
from pathlib import Path
from unittest.mock import MagicMock

# 必須在 import app 之前設定，因為 app.config / app.models.database 在 import 時就讀取設定。
_DATA_DIR = Path(tempfile.mkdtemp(prefix="learnai-test-"))
(_DATA_DIR / "db").mkdir()
os.environ.update(
    {
        "ENVIRONMENT": "test",
        "SECRET_KEY": "test-secret-key-with-at-least-32-bytes!!",
        "DATA_DIR": str(_DATA_DIR),
        "DATABASE_URL": f"sqlite+aiosqlite:///{_DATA_DIR}/db/learnai.db",
        "CHROMA_PATH": str(_DATA_DIR / "chroma"),
        # 連不到的 Redis：rate limit 會走 fallback 放行，測試不需要真的 Redis。
        "REDIS_URL": "redis://127.0.0.1:1/0",
        "LLM_API_KEY": "test-key",
    }
)

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy import update  # noqa: E402

from app.dependencies import get_chroma  # noqa: E402
from app.main import app  # noqa: E402
from app.models.database import SessionLocal, engine, init_db  # noqa: E402
from app.models.tables import Base, Document, User  # noqa: E402
from app.services.chroma_service import ChromaService  # noqa: E402


@pytest.fixture(autouse=True)
def no_celery(monkeypatch):
    """不真的派送背景任務，只記錄呼叫。"""
    from app.services import document_service

    task = MagicMock()
    monkeypatch.setattr(document_service, "process_document", task)
    return task


@pytest.fixture
async def client():
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)
    await init_db()
    chroma = get_chroma()
    if any(c.name == "documents" for c in chroma.list_collections()):
        chroma.delete_collection("documents")
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


@pytest.fixture
def register(client):
    async def _register(username: str, password: str = "password123", role: str | None = None):
        res = await client.post(
            "/auth/register",
            json={"username": username, "email": f"{username}@example.com", "password": password},
        )
        assert res.status_code == 200, res.text
        data = res.json()
        if role:
            await set_role(data["user"]["id"], role)
            data["user"]["role"] = role
        data["id"] = data["user"]["id"]
        data["headers"] = {"Authorization": f"Bearer {data['access_token']}"}
        return data

    return _register


async def set_role(user_id: str, role: str) -> None:
    async with SessionLocal() as db:
        await db.execute(update(User).where(User.id == user_id).values(role=role))
        await db.commit()


@pytest.fixture
def make_doc(client):
    """直接建立一份已處理完成的文件，可選擇寫入向量索引（固定 embedding，不呼叫 LLM）。"""

    async def _make_doc(
        user_id: str, text: str = "教材內容。", status: str = "ready", filename="notes.md"
    ) -> str:
        async with SessionLocal() as db:
            doc = Document(
                user_id=user_id,
                filename=filename,
                file_type="md",
                file_size=len(text.encode()),
                local_path="",
                status=status,
                page_count=1,
                chunk_count=1,
            )
            db.add(doc)
            await db.commit()
            doc_id = doc.id
        if status == "ready":
            await ChromaService().upsert_chunks(
                user_id,
                doc_id,
                filename,
                [{"text": text, "page_num": 1, "chunk_index": 0}],
                [FAKE_EMBEDDING],
            )
        return doc_id

    return _make_doc


FAKE_EMBEDDING = [0.1] * 8
