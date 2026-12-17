"""心智圖樹狀結構：LLM 輸出正規化、JSON 修復、Markdown 互轉。"""

import pytest
from fastapi import HTTPException

from app.services.mindmap_tree_service import (
    MAX_CHILDREN,
    _parse_mindmap_children_json,
    _parse_mindmap_json,
    count_nodes,
    find_node_path,
    markdown_to_tree,
    normalize_mindmap_tree,
    tree_to_markdown,
)


def test_normalize_builds_root_children_and_source_refs():
    parsed = {
        "title": "排序演算法",
        "root": {
            "title": "排序",
            "children": [
                {"title": "快速排序", "type": "process", "source_refs": [{"page": "3"}]},
                {"title": "合併排序", "children": ["分治法"]},
            ],
        },
    }

    tree = normalize_mindmap_tree(parsed, doc_id="doc-1", fallback_title="備用")

    root = tree["root"]
    assert tree["title"] == "排序演算法"
    assert root["title"] == "排序"
    assert [c["title"] for c in root["children"]] == ["快速排序", "合併排序"]
    assert root["children"][0]["type"] == "process"
    assert root["children"][0]["source_refs"][0] == {
        "doc_id": "doc-1",
        "page_num": 3,
        "chunk_index": None,
        "label": None,
    }
    assert root["children"][1]["children"][0]["title"] == "分治法"
    assert root["children"][1]["children"][0]["parent_id"] == "n-1"


def test_normalize_drops_duplicates_blank_titles_and_unknown_types():
    parsed = {
        "nodes": [
            {"title": "概念 A", "type": "weird"},
            {"title": "概念 A"},
            {"title": "   "},
            42,
        ]
    }

    tree = normalize_mindmap_tree(parsed, doc_id="d", fallback_title="主題")

    children = tree["root"]["children"]
    assert tree["root"]["title"] == "主題"
    assert [c["title"] for c in children] == ["概念 A"]
    assert children[0]["type"] == "concept"


def test_normalize_caps_number_of_children():
    parsed = {"children": [f"節點 {i}" for i in range(MAX_CHILDREN + 5)]}

    tree = normalize_mindmap_tree(parsed, doc_id="d", fallback_title="t")

    assert len(tree["root"]["children"]) == MAX_CHILDREN


def test_normalize_rejects_non_dict_input():
    with pytest.raises(HTTPException) as exc:
        normalize_mindmap_tree(["not", "a", "dict"], doc_id="d", fallback_title="t")

    assert exc.value.status_code == 500


def test_parse_mindmap_json_repairs_truncated_output():
    truncated = '```json\n{"title": "T", "root": {"title": "R", "children": [{"title": "A"},'

    parsed = _parse_mindmap_json(truncated, fallback_title="F")

    assert parsed["root"]["children"] == [{"title": "A"}]


def test_parse_mindmap_json_falls_back_to_bullet_labels():
    parsed = _parse_mindmap_json("- 第一點\n- 第二點\n- 第一點", fallback_title="F")

    assert parsed["title"] == "F"
    assert [c["title"] for c in parsed["root"]["children"]] == ["第一點", "第二點"]


def test_parse_children_json_with_garbage_returns_empty_children():
    assert _parse_mindmap_children_json("完全不是 JSON") == {"children": []}


def test_markdown_tree_roundtrip_keeps_hierarchy():
    markdown = "# 資料結構\n## 線性結構\n- 陣列\n- 鏈結串列\n  - 雙向鏈結\n## 樹\n- 二元樹"

    tree = markdown_to_tree(markdown, doc_id="d")

    assert tree["title"] == "資料結構"
    assert count_nodes(tree) == 7
    assert tree_to_markdown(tree) == markdown


def test_find_node_path_returns_ancestors_or_none():
    tree = markdown_to_tree("# 根\n## 子\n- 孫", doc_id="d")
    grandchild_id = tree["root"]["children"][0]["children"][0]["id"]

    path = find_node_path(tree, grandchild_id)

    assert [n["title"] for n in path] == ["根", "子", "孫"]
    assert find_node_path(tree, "missing") is None
    assert find_node_path({}, "root") is None
    assert count_nodes({}) == 0
