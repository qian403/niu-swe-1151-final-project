import string
from datetime import timedelta

import pytest
import yaml
from fastapi import HTTPException

from app.services.chunker import chunk_text
from app.services.json_utils import from_json_list, parse_json_llm
from app.services.prompt_loader import PROMPTS_DIR, load_prompt
from app.services.security import (
    create_access_token,
    create_token,
    decode_token,
    hash_password,
    verify_password,
)


def test_password_hash_roundtrip():
    hashed = hash_password("password123")

    assert hashed != "password123"
    assert verify_password("password123", hashed)
    assert not verify_password("password124", hashed)


# TC-02：過期、類型錯誤的 token
def test_decode_token_checks_type_and_expiry():
    token = create_access_token("user-1")

    assert decode_token(token, "access")["sub"] == "user-1"
    with pytest.raises(HTTPException) as wrong_type:
        decode_token(token, "refresh")
    expired = create_token("user-1", "access", timedelta(seconds=-1))
    with pytest.raises(HTTPException) as expired_exc:
        decode_token(expired, "access")

    assert wrong_type.value.status_code == 401
    assert expired_exc.value.status_code == 401


# TC-24：去除 code fence
def test_parse_json_llm_accepts_plain_and_fenced_json():
    assert parse_json_llm('{"a": 1}') == {"a": 1}
    assert parse_json_llm('```\n{"a": 1}\n```') == {"a": 1}


def test_from_json_list_falls_back_to_empty_list():
    assert from_json_list("[1, 2]") == [1, 2]
    assert from_json_list('{"a": 1}') == []
    assert from_json_list("not json") == []


# TC-R07：無頁碼標記時頁碼為 1
def test_chunk_text_without_page_markers_defaults_to_page_one():
    chunks = chunk_text("只有一句話。")

    assert chunks == [{"text": "只有一句話。", "page_num": 1, "chunk_index": 0}]


# TC-R07：512/64 切分
def test_chunk_text_respects_chunk_size_and_keeps_indexes_sequential():
    text = "=== 第 1 頁 ===\n" + "這是一個句子。" * 30

    chunks = chunk_text(text, chunk_size=50, overlap=10)

    assert len(chunks) > 1
    assert [c["chunk_index"] for c in chunks] == list(range(len(chunks)))
    assert all(len(c["text"]) <= 50 + 10 for c in chunks)


def test_chunk_text_ignores_empty_input():
    assert chunk_text("") == []


# AI-MTR-001：提示詞集中管理且可格式化
@pytest.mark.parametrize("path", sorted(PROMPTS_DIR.glob("*.yaml")), ids=lambda p: p.stem)
def test_every_prompt_formats_with_its_placeholders(path):
    raw = yaml.safe_load(path.read_text(encoding="utf-8"))["system"]
    fields = {name for _, name, _, _ in string.Formatter().parse(raw) if name}

    system, cfg = load_prompt(path.stem, **{name: f"<{name}>" for name in fields})

    assert system.strip()
    assert "system" not in cfg
    for name in fields:
        assert f"<{name}>" in system
