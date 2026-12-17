# LearnAI 測試報告

軟體工程期末專案，2026-12-17。

這份報告記錄這次補上的測試範例，以及整個專案（後端＋前端）跑完測試和覆蓋率的結果。原本 repo 已經有 pytest 和 Vitest 的測試，這次沿用同一套工具，只補覆蓋率低的模組，沒有改任何功能程式碼。

## 1. 測試環境與工具

| 項目 | 版本 |
|------|------|
| 作業系統 | macOS 27.2 |
| Python | 3.12.12 |
| pytest / pytest-asyncio | 9.2.0 / 1.5.0 |
| pytest-cov（coverage.py） | 7.1.0（7.18.0） |
| httpx（API 測試用 ASGI client） | 0.29.0 |
| FastAPI / SQLAlchemy / ChromaDB | 0.168.1 / 2.1.10 / 1.5.9 |
| Node.js | 22.23.4 |
| Vitest / @vitest/coverage-v8 | 3.2.7 / 3.2.7 |
| @testing-library/react / jsdom | 16.3.3 / 31.3.0 |

執行方式：

```bash
# 後端
cd backend
uv pip install -e ".[dev]"
pytest -q              # 測試
pytest --cov           # 測試 + 覆蓋率

# 前端
cd frontend
npm ci
npm test               # 測試
npm run coverage       # 測試 + 覆蓋率
```

測試時不會真的連 LLM、Redis、Celery：LLM 用 monkeypatch 換成假物件（固定回傳文字和向量），Redis 推播換成記錄用的函式，Celery 任務改成直接呼叫 async 主體。資料庫用暫存目錄的 SQLite，ChromaDB 用暫存目錄的 PersistentClient。

## 2. 測試範圍與策略

**單元測試**：測單一函式或模組，外部依賴都換成假的。

- 心智圖樹狀結構（`mindmap_tree_service`）：LLM 輸出正規化、去重、數量上限、壞掉的 JSON 修復、Markdown 互轉、找節點路徑。
- 成本與配額（`cost_service`）：不同模型和功能的計價、80% / 100% 配額門檻、超額回 429。
- 文件轉圖片（`converter`）：PDF 轉 PNG、Markdown 不轉、不支援的副檔名。
- OCR（`ocr_service`）：頁碼標記、進度回報、快取命中不再呼叫 LLM、失敗時錯誤訊息要帶頁碼和模型。
- 前端上傳（`apiUploadWithProgress`、`apiUpload`）：進度百分比、錯誤訊息、網路錯誤 / 逾時 / 取消、401 自動刷新 token。
- 前端生成任務 hook（`useGenerationTask`）：載入進行中任務、WebSocket 更新、輪詢、成功只觸發一次、失敗顯示錯誤。
- 前端元件：`LoadingButton`、`StreamingText`。

**整合測試**：從 HTTP API 打進去，走過 router → service → DB / ChromaDB 的完整流程。

- 文件處理流程（新增）：上傳 → 背景處理（轉檔、OCR、切分、向量化）→ 文件變成 ready，並且 ChromaDB 查得到內容。
- 原本就有的 API 整合測試（帳號、文件、RAG 問答、課程、學習工具、筆記）照常跑，對應 SRS 附錄 B 的 TC-03 ~ TC-22。

頁面元件（`pages/*.tsx`）很大、大多是畫面組合，這次沒有寫元件測試，所以前端覆蓋率只算 `lib`、`store` 和有測的兩個元件。

## 3. 測試案例表

這裡只列這次新增的 56 個測試（後端 34、前端 22）。原本的 142 個測試結果放在第 4 節的總數裡。

### 3.1 後端單元測試

| 編號 | 測試項目 | 輸入 | 預期結果 | 實際結果 | 通過 |
|------|---------|------|---------|---------|:---:|
| U-01 | 心智圖正規化 | 有 root、children、source_refs 的 JSON | 子節點標題、類型、頁碼、parent_id 正確 | 符合 | ✅ |
| U-02 | 去重與無效節點 | 重複標題、空白標題、數字、未知 type | 只留一個「概念 A」，type 變成 concept | 符合 | ✅ |
| U-03 | 子節點上限（邊界） | MAX_CHILDREN + 5 個子節點 | 只保留 MAX_CHILDREN 個 | 符合 | ✅ |
| U-04 | 錯誤輸入 | list 而不是 dict | HTTPException 500 | 符合 | ✅ |
| U-05 | 修復截斷的 JSON | 包在 \`\`\`json 裡、少了結尾括號 | 修好並取出 children | 符合 | ✅ |
| U-06 | 完全不是 JSON 的輸出 | `- 第一點` 這種清單（含重複） | 退回用清單項目當節點，自動去重 | 符合 | ✅ |
| U-07 | 子節點解析失敗 | 一段純文字 | 回傳 `{"children": []}` | 符合 | ✅ |
| U-08 | Markdown ↔ 樹 | 三層的 Markdown 標題與清單 | 節點數 7，轉回 Markdown 與原文相同 | 符合 | ✅ |
| U-09 | 找節點路徑 | 孫節點 id、不存在的 id、空樹 | 回傳 根→子→孫；找不到回 None；空樹節點數 0 | 符合 | ✅ |
| U-10 | 聊天計價 | 1000 tokens、gpt-4o-mini、chat | 0.0006 USD（用 output 單價） | 符合 | ✅ |
| U-11 | Embedding 計價 | 2000 tokens、gpt-4o、embed | 0.005 USD（用 input 單價） | 符合 | ✅ |
| U-12 | 模型名稱帶前綴 / 單一費率 | `openai/gpt-4o-mini`、`{"custom": 0.002}` | 能對到 gpt-4o-mini；單一費率正確 | 符合 | ✅ |
| U-13 | 未知模型、0 token（邊界） | `no-such-model`、0 tokens | 費用 0 | 符合 | ✅ |
| U-14 | 輸入輸出分開計價 | 1000 in + 1000 out、gpt-4o | 0.0125 USD，回傳單價快照 | 符合 | ✅ |
| U-15 | Embedding 忽略輸出 | 1000 in + 9999 out、embedding | 只算 input，0.00002 USD | 符合 | ✅ |
| U-16~19 | 配額門檻（邊界） | 已用 0 / 799 / 800 / 1000，額度 1000 | ok / ok / warning / exceeded | 符合 | ✅ |
| U-20 | 額度為 0（邊界） | token_quota = 0 | exceeded | 符合 | ✅ |
| U-21 | 沒有 db 或 user | `None` | 直接略過，不丟錯 | 符合 | ✅ |
| U-22 | 配額用完 | 額度 100、已用 100 | HTTP 429，code = quota_exceeded | 符合 | ✅ |
| U-23 | PDF 轉圖片 | 3 頁 PDF | page_001~003.png，檔頭是 PNG | 符合 | ✅ |
| U-24 | Markdown 不轉圖 | `a.md` | 空清單 | 符合 | ✅ |
| U-25 | 不支援的格式 | `a.exe` | ValueError | 符合 | ✅ |
| U-26 | Office 轉檔錯誤訊息 | stdout 空、stderr 有內容 | 顯示 `<empty>` 和 stderr | 符合 | ✅ |
| U-27 | OCR 正常流程 | 2 張圖 | 帶「=== 第 N 頁 ===」標記；進度 (1,2)(2,2)；寫入快取 | 符合 | ✅ |
| U-28 | OCR 快取 | 已有第 1 頁快取 | 用快取內容，不呼叫 LLM | 符合 | ✅ |
| U-29 | OCR 失敗 | Vision 丟 TimeoutError | RuntimeError，訊息含頁碼、檔名、模型；不寫快取 | 符合 | ✅ |
| U-30 | OCR 沒有頁面（邊界） | 空清單 | 回傳空字串 | 符合 | ✅ |

### 3.2 後端整合測試

| 編號 | 測試項目 | 輸入 | 預期結果 | 實際結果 | 通過 |
|------|---------|------|---------|---------|:---:|
| I-01 | Markdown 上傳到可問答 | 上傳 `notes.md` 後執行背景處理 | 狀態 ready、chunk ≥ 1、ChromaDB 查得到「分治法」、推播 embedding → doc_ready | 符合 | ✅ |
| I-02 | PDF 上傳走 OCR | 上傳 2 頁 PDF 後執行背景處理 | ready、page_count = 2、OCR 進度 50 → 100、內容 API 回傳 OCR 文字 | 符合 | ✅ |
| I-03 | 處理失敗 | 3000+ 字的錯誤訊息 | 狀態 error，訊息截到 2000 字，推播 error | 符合 | ✅ |
| I-04 | 多租戶隔離 | 用 bob 的 user_id 處理 alice 的文件 | 不處理、不推播，文件不會變 ready | 符合 | ✅ |

### 3.3 前端測試

| 編號 | 測試項目 | 輸入 | 預期結果 | 實際結果 | 通過 |
|------|---------|------|---------|---------|:---:|
| F-01 | 上傳進度 | 進度事件 50%、100%，回 200 | 進度 50 → 99 → 100，帶 token 與 credentials | 符合 | ✅ |
| F-02 | 無效進度事件（邊界） | total = 0、lengthComputable = false | 忽略，只在完成時回報 100 | 符合 | ✅ |
| F-03 | 上傳錯誤 | 413 + `{"detail": "檔案過大"}` | ApiError，訊息「HTTP 413: 檔案過大」 | 符合 | ✅ |
| F-04 | 空的錯誤內容 | 502、空 body | 「HTTP 502: Bad Gateway」 | 符合 | ✅ |
| F-05~07 | 網路錯誤 / 逾時 / 取消 | XHR onerror / ontimeout / onabort | status 0 與對應中文訊息 | 符合 | ✅ |
| F-08 | 401 自動刷新 | 第一次 401、第二次 200 | 刷新 token 後重傳，新請求用新 token | 符合 | ✅ |
| F-09 | 刷新失敗 | 401，refresh 也失敗 | 清掉 token，導向 /login | 符合 | ✅ |
| F-10 | 一般上傳 | `apiUpload` | multipart 的 `file` 欄位，不手動設 Content-Type | 符合 | ✅ |
| F-11 | 載入進行中任務 | API 回傳一筆 running 任務 | task 被設定、active = true、連上 WebSocket | 符合 | ✅ |
| F-12 | matchTask 篩選 | 兩筆任務，只要 id = b | 選到 b | 符合 | ✅ |
| F-13 | watch() 新任務 | `{task_id, status: "queued"}` | 建立排隊中的暫存任務 | 符合 | ✅ |
| F-14 | 成功只觸發一次 | 同一個成功通知收兩次 | onSuccess 只呼叫一次 | 符合 | ✅ |
| F-15 | 失敗與其他 kind | 先收 mindmap 通知，再收 quiz 失敗 | mindmap 不理；quiz 顯示「LLM 逾時」 | 符合 | ✅ |
| F-16 | 輪詢 | running 任務，時間快轉 2 秒 | 查詢到 succeeded，觸發 onSuccess | 符合 | ✅ |
| F-17 | LoadingButton 一般狀態 | 點擊 | 可以點，onClick 觸發 | 符合 | ✅ |
| F-18 | LoadingButton 載入中 | loading + loadingText | disabled、aria-busy、顯示 loadingText | 符合 | ✅ |
| F-19 | LoadingButton 沒給 loadingText | loading | 仍顯示原本文字 | 符合 | ✅ |
| F-20 | StreamingText 正常串流 | 兩個 chunk + citations | 以 Markdown 顯示粗體、回報引用、結束後游標消失 | 符合 | ✅ |
| F-21 | StreamingText 錯誤事件 | chunk + error | 顯示「[錯誤：逾時]」，不丟例外 | 符合 | ✅ |
| F-22 | StreamingText 進行中 | 不會結束的串流 | 顯示閃爍游標 | 符合 | ✅ |

## 4. 執行結果摘要

| | 測試數 | 通過 | 失敗 |
|---|---:|---:|---:|
| 後端（pytest） | 124（原本 90 + 新增 34） | 124 | 0 |
| 前端（Vitest） | 74（原本 52 + 新增 22） | 74 | 0 |
| **合計** | **198** | **198** | **0** |

通過率 100%。前後端各連續跑 3 次，結果都一樣，沒有不穩定的測試。另外 `ruff check`、`tsc --noEmit`、`npm run build` 也都通過。

### 覆蓋率

後端（只列這次有補測試的模組，以及整體）：

| 模組 | 補測試前 | 補測試後 |
|------|---:|---:|
| `services/ocr_service.py` | 29% | 100% |
| `tasks/document_tasks.py` | 23% | 91% |
| `services/mindmap_tree_service.py` | 14% | 63% |
| `services/cost_service.py` | 26% | 56% |
| `services/converter.py` | 18% | 54% |
| **後端整體（`app/`）** | **47%** | **53%** |

後端整體覆蓋率不高，主要是 `admin_service`、`courses_service`、`learning_service` 這幾個大檔案很多分支（後台統計、批次操作）沒有測到；`converter` 剩下的部分是要真的裝 LibreOffice 才會跑到的 Office 轉檔。

前端（範圍：`src/lib`、`src/store`、`LoadingButton`、`StreamingText`）：

| 檔案 | Statements | Branches | Functions | Lines |
|------|---:|---:|---:|---:|
| `lib/api.ts` | 97.63%（原 68.72%） | 88.29% | 100% | 97.63% |
| `lib/generation.ts` | 90.99%（原 0%） | 81.25% | 100% | 90.99% |
| `lib/stream.ts` | 100% | 95.83% | 100% | 100% |
| `lib/ws.ts` | 95.23% | 86.95% | 100% | 95.23% |
| `store/auth.ts` | 100% | 100% | 80% | 100% |
| `components/app/LoadingButton.tsx` | 100% | 100% | 100% | 100% |
| `components/app/StreamingText.tsx` | 100% | 91.66% | 100% | 100% |
| **合計** | **96.56%** | **89.05%** | **97.36%** | **96.56%** |

## 5. 發現的問題與結論

這次新增的測試全部一次通過，**沒有發現功能上的 bug**，所以沒有改任何功能程式碼。

測試過程中看到兩個不影響功能的小問題，順手記下來：

1. FastAPI 的 `@app.on_event("startup")` 已經被標成 deprecated（`app/main.py:108`），之後升級 FastAPI 可能會被移除，建議改成 lifespan。
2. `HTTP_413_REQUEST_ENTITY_TOO_LARGE` 在新版 Starlette 也是 deprecated（`document_service.py` 上傳大小檢查），建議改用 `HTTP_413_CONTENT_TOO_LARGE`。

結論：主要流程（帳號、上傳、OCR、向量化、RAG 問答、學習工具、課程）都有測試涵蓋，多租戶隔離也有正反兩面的測試。比較弱的是後台管理和課程的批次操作，以及前端頁面元件，之後有時間可以再補。

## 6. 實際測試輸出（節錄）

後端：

```text
$ pytest --cov
platform darwin -- Python 3.12.12, pytest-9.2.0, pluggy-1.7.0
tests/test_mindmap_tree.py::test_normalize_builds_root_children_and_source_refs PASSED
tests/test_mindmap_tree.py::test_parse_mindmap_json_repairs_truncated_output PASSED
tests/test_cost_service.py::test_quota_status_thresholds[800-80-warning] PASSED
tests/test_cost_service.py::test_check_quota_raises_429_when_used_up PASSED
tests/test_ocr_converter.py::test_ocr_reuses_cache_instead_of_calling_llm PASSED
tests/test_ocr_converter.py::test_ocr_failure_message_names_page_and_model PASSED
tests/test_document_pipeline.py::test_markdown_upload_is_processed_to_ready_and_indexed PASSED
tests/test_document_pipeline.py::test_pdf_upload_runs_convert_and_ocr_with_progress PASSED
tests/test_document_pipeline.py::test_processing_ignores_other_users_document PASSED
...
app/services/ocr_service.py               38      0   100%
app/tasks/document_tasks.py               69      6    91%
app/services/mindmap_tree_service.py     421    154    63%
TOTAL                                   5873   2786    53%
============================= 124 passed in 26.59s =============================
```

前端：

```text
$ npm run coverage
 RUN  v3.2.7
      Coverage enabled with v8
 ✓ src/lib/upload.test.ts (10 tests) 11ms
 ✓ src/lib/api.test.ts (20 tests) 12ms
 ✓ src/lib/stream.test.ts (14 tests) 13ms
 ✓ src/lib/ws.test.ts (11 tests) 29ms
 ✓ src/store/auth.test.ts (7 tests) 9ms
 ✓ src/lib/generation.test.tsx (6 tests) 122ms
 ✓ src/components/app/components.test.tsx (6 tests) 58ms

 Test Files  7 passed (7)
      Tests  74 passed (74)

All files          |   96.56 |    89.05 |   97.36 |   96.56 |
```
