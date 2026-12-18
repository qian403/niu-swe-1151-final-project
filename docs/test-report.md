# LearnAI 測試報告

軟體工程期末專案，2026-12-17 初版，2026-12-18 對齊需求規格書（期末整合版）。

這份報告記錄專案（後端＋前端）的測試、覆蓋率，以及和《LearnAI 系統需求規格書（期末整合版）》測試需求的對照。測試沿用 pytest 和 Vitest，只改測試，沒有改功能程式碼和規格書。

- 12/17：補覆蓋率低的模組（第 3 節）。
- 12/18：逐條對照規格書的測試需求，補上缺的測試，測試名稱或註解標上規格書編號（第 4 節）。同一天規格書改成期末整合版，再補閃卡細項和新的驗收條件，對照表改成新版（4.7 列出差異）。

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
- 原本就有的 API 整合測試（帳號、文件、RAG 問答、課程、學習工具、筆記）照常跑，對應 SRS 附錄 B 的 TC-01 ~ TC-24。
- 規格書對齊測試（12/18 新增）：`backend/tests/test_srs_requirements.py`、`frontend/src/pages/FlashcardsPage.test.tsx`，以及 `stream.test.ts` 的停止串流案例。原有測試只缺編號的，在註解補上新版編號（例如 TC-R14-07）。

頁面元件（`pages/*.tsx`）大多是畫面組合，只寫了閃卡頁的測試（翻面才能評分、評分按鈕分數、今日複習計數、批次刪除、存為筆記、沒有教材時停用生成、AI 提示），前端覆蓋率仍只算 `lib`、`store` 和兩個共用元件。

需要真的 AI 服務、真實部署或真人操作的項目（OCR 準確度、生成品質、效能 P95、易用性、瀏覽器相容性、部署和備份演練）不做自動化，在第 4 節標成「人工」。

## 3. 12/17 補的測試案例

這裡只列 12/17 新增的 56 個測試（後端 34、前端 22）。12/18 為對齊規格書新增的測試列在第 4 節。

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

## 4. 規格書測試需求對照表

來源：《LearnAI 系統需求規格書（期末整合版）》，「位置」欄填章節或附錄編號。範圍包含各子系統的效能需求（PER）、測試需求（STR）、附錄 B 的 TC-01 ~ TC-30、TC-R01 ~ TC-R28、TC-R06-B、閃卡細項 TC-R14-01 ~ TC-R14-10 和 TC-NFR01 ~ TC-NFR08，共 97 條。附錄 B.3 的 U-01 ~ U-30、I-01 ~ I-04、F-01 ~ F-22 就是第 3 節 12/17 補的測試，編號和內容都對得上，不另外計入。

「狀態」欄：原有＝12/17 以前就有測試；新增＝12/18 補的；人工＝要真的 AI 服務、真實部署或真人操作，沒有自動化；文件＝規定測試紀錄怎麼寫，由這份報告滿足。

測試檔簡寫：`auth`＝test_api_auth、`docs`＝test_api_documents、`rag`＝test_api_rag、`courses`＝test_api_courses、`learning`＝test_api_learning、`notes`＝test_api_notes、`pipeline`＝test_document_pipeline、`srs`＝test_srs_requirements（以上在 `backend/tests/`）；`*.test.ts(x)` 在 `frontend/src/`。

### 4.1 各子系統的效能與測試需求

| 編號 | 位置 | 規格重點 | 對應測試 | 狀態 | 結果 |
|------|------|---------|---------|------|------|
| LA-PER-001 | 2.4 | API P95 ≤ 1 秒、AI 首段 P95 ≤ 5 秒 | srs `test_tc_nfr06_reference_latency_in_test_env` | 新增＋人工 | 測試環境參考值通過；正式量測待實機 |
| LA-PER-002 | 2.4 | 記錄登入、列表、問答、教材處理耗時 | — | 人工 | 未執行 |
| LA-STR-001 | 2.5 | 教師＋兩學生串接全流程，未登入與跨帳號被拒 | srs `test_la_str_001_teacher_and_two_students_end_to_end` | 新增 | 通過 |
| LA-STR-002 | 2.5 | 紀錄含版本、環境、輸入、步驟、預期、實際 | 本報告第 1、3、4 節 | 文件 | 符合 |
| UI-PER-001 | 3.4 | 上傳百分比與背景進度分開；等伺服器確認才顯示完成 | `upload.test.ts`（F-01 進度 50 → 99 → 100）、`generation.test.tsx` | 原有 | 通過 |
| UI-PER-002 | 3.4 | 串流即時顯示；按停止後不再追加文字 | `stream.test.ts` "stops yielding chunks once the request is aborted" | 新增 | 通過；停止前後畫面與時間紀錄待人工 |
| UI-STR-001 | 3.5 | 正誤登入、過期憑證、20 頁 PDF 與 EXE、刪除、串流停止、3 張閃卡、5 題測驗、窄螢幕、任務恢復 | auth、docs、srs `test_ui_str_001_twenty_page_pdf...`、`stream.test.ts` stop、learning TC-10/11/19 | 原有＋新增 | 通過；窄螢幕待人工 |
| UI-STR-002 | 3.5 | 同 LA-STR-002 | 本報告 | 文件 | 符合 |
| BE-PER-001 | 4.4 | 50 MB、500 MB、同時 10 份、100 頁截斷並提示 | docs `test_tc04_*`、srs `test_tc_nfr04_*` | 原有＋新增 | 通過；截斷時沒有提示使用者（見 6.2） |
| BE-PER-002 | 4.4 | 有效與超限資料測試 | 同上 | 原有＋新增 | 通過 |
| BE-STR-001 | 4.5 | 憑證、角色、加入碼、私人教材、共享取消、重登 | auth、courses、docs、learning TC-12 | 原有 | 通過 |
| BE-STR-002 | 4.5 | 同 LA-STR-002 | 本報告 | 文件 | 符合 |
| AI-PER-001 | 5.4 | 20 個關鍵詞至少 18、10 題至少 8 題命中 | — | 人工 | 要真實 Vision/Embedding，未執行 |
| AI-PER-002 | 5.4 | 固定教材比對辨識與檢索 | — | 人工 | 未執行 |
| AI-STR-001 | 5.5 | OCR/引用/摘要品質；5 題四選一、5 張卡格式、重複、不足回報 | srs `test_tc24_*` | 新增＋人工 | 格式檢查通過；重複卡片預期失敗；品質待人工 |
| AI-STR-002 | 5.5 | 同 LA-STR-002 | 本報告 | 文件 | 符合 |
| QA-PER-001 | 6.4 | push main/PR 觸發前後端檢查、/health/live；CI 10 分、部署 60 分 | srs `test_tc_nfr05_ci_runs_...`、auth `test_liveness` | 原有＋新增 | 通過；耗時看 GitHub Actions 紀錄 |
| QA-PER-002 | 6.4 | 記錄部署與 CI 耗時 | — | 人工 | 未執行 |
| QA-STR-001 | 6.5 | 依 TC-R01~28、TC-NFR01~08、閃卡 10 項、TC-R06-B 驗收並記錄 | 本表 4.3 ~ 4.5 | 文件 | 符合 |
| QA-STR-002 | 6.5 | 同 LA-STR-002 | 本報告 | 文件 | 符合 |

### 4.2 原整合案例 TC-01 ~ TC-30（附錄 B.8）

| 編號 | 情境 | 對應測試 | 狀態 | 結果 |
|------|------|---------|------|------|
| TC-01 | 正確/錯誤登入 | auth `test_login_with_username_or_email`、`test_login_rejects_wrong_password`；`auth.test.ts` | 原有 | 通過 |
| TC-02 | 憑證逾期與 refresh | auth `test_me_requires_valid_access_token`、`test_refresh_*`；`test_utils` `test_decode_token_*`；`api.test.ts` | 原有 | 通過 |
| TC-03 | 四種教材上傳 | docs `test_tc03_*`；pipeline MD/PDF 到 ready | 原有 | 通過；PPTX/DOCX 真實轉檔＋OCR 待人工 |
| TC-04 | 不支援/超限 | docs `test_tc04_*`；`upload.test.ts` 錯誤訊息 | 原有 | 通過 |
| TC-05 | 私人資源隔離 | docs `test_tc05_*`；notes `test_notes_are_isolated_between_users` | 原有 | 通過 |
| TC-06 | 共享與取消 | courses `test_tc06_*` | 原有 | 通過 |
| TC-07 | AI 資料隔離 | rag `test_tc07_*` | 原有 | 通過 |
| TC-08 | 串流與引用 | rag `test_tc08_*`；`stream.test.ts`、`components.test.tsx` | 原有 | 通過；真實模型 5 題待人工 |
| TC-09 | 停止與嚴格模式 | rag `test_tc09_*`；`stream.test.ts` stop | 原有＋新增 | 通過 |
| TC-10 | 閃卡翻面評分 | learning `test_tc10_*`；`FlashcardsPage.test.tsx` 翻面才可評分 | 原有＋新增 | 通過 |
| TC-11 | 5 題錯 2 題、錯題本 | learning `test_tc11_*` | 原有 | 通過 |
| TC-12 | 重登後資料仍在 | learning `test_tc12_*` | 原有 | 通過 |
| TC-13 | 課程加入 | courses `test_tc13_*` | 原有 | 通過 |
| TC-14 | 教師共享資格 | courses `test_tc14_*` | 原有 | 通過 |
| TC-15 | 公告/作業/求助、通知 | courses `test_tc15_*`；srs `test_tc15_published_announcement_notifies_members` | 原有＋新增 | 通過（通知以假的推播函式驗證） |
| TC-16 | 管理權限與稽核 | auth `test_admin_routes_reject_students`、`test_tc16_*` | 原有 | 通過 |
| TC-17 | 資料匯出與刪除 | learning `test_tc17_*` | 原有 | 通過 |
| TC-18 | 封存與刪除 | docs `test_tc18_*` | 原有 | 通過 |
| TC-19 | 背景任務恢復 | learning `test_tc19_*`；`generation.test.tsx` | 原有 | 通過 |
| TC-20 | OCR 18/20 關鍵詞、重建索引不重複 | srs `test_tc20_reprocessing_does_not_duplicate_index` | 新增＋人工 | 不重複通過；OCR 準確度待人工 |
| TC-21 | 檢索前 5 筆 8/10 命中 | （授權部分見 TC-07） | 人工 | 要真實 Embedding，未執行 |
| TC-22 | 逾時、限流、無教材 | rag `test_tc22_*`；srs `test_tc22_rate_limited_*`、`test_tc22_blank_question_*` | 原有＋新增 | 通過 |
| TC-23 | 摘要品質 5 取 4 | （產生與取回見 TC-R12） | 人工 | 未執行 |
| TC-24 | 5 題 5 卡、破損 JSON、不足 | srs `test_tc24_*`；`test_utils`、`test_learning_service` | 原有＋新增 | 通過；重複卡片預期失敗；數量不足沒有說明（見 6.2） |
| TC-25 | CI 檢查、故意失敗阻擋合併 | srs `test_tc_nfr05_ci_runs_...` | 新增＋人工 | 設定檢查通過；阻擋合併要在 GitHub 設分支保護 |
| TC-26 | 整體驗收 20 案例 | — | 人工 | 未執行 |
| TC-27 | 錯誤追蹤與回歸 | （BUG-C01 見 TC-R06-B） | 人工 | 未執行 |
| TC-28 | 乾淨部署 60 分鐘 | — | 人工 | 未執行 |
| TC-29 | 備份還原 | — | 人工 | 未執行 |
| TC-30 | 手冊與展示彩排 | — | 人工 | 未執行 |

### 4.3 功能驗收案例 TC-R01 ~ TC-R28、TC-R06-B（附錄 A、B.4、B.7）

| 編號 | 驗收重點 | 對應測試 | 狀態 | 結果 |
|------|---------|---------|------|------|
| TC-R01 | 首帳號 admin、後續 student、錯誤密碼 401 | auth `test_first_user_is_admin_*`、`test_login_rejects_wrong_password` | 原有 | 通過 |
| TC-R02 | refresh 只重試一次、登出撤銷更新憑證 | `api.test.ts` retries only once；srs `test_tc_r02_logout_clears_refresh_cookie` | 原有＋新增 | 通過；伺服端沒有撤銷 token（見 6.2） |
| TC-R03 | 學生呼叫 admin 403、私人文件不可見 | auth `test_admin_routes_reject_students`；docs `test_tc05_*` | 原有 | 通過 |
| TC-R04 | 未同意 403、四格式排入任務 | docs `test_tc03_*` | 原有 | 通過 |
| TC-R05 | EXE 400、超大 413、超量 429 | docs `test_tc04_*` | 原有 | 通過 |
| TC-R06 | 掃描 PDF 到 ready、失敗可見 | pipeline `test_pdf_upload_*`、`test_processing_error_*` | 原有＋人工 | 通過（OCR 用假物件）；真實掃描教材待人工 |
| TC-R06-B | 空白 Markdown 不應變成可用 ready（BUG-C01） | srs `test_tc_r06b_blank_markdown_should_not_become_ready` | 新增 | 預期失敗（xfail）：要改 `document_tasks.py` |
| TC-R07 | 片段保留頁碼並可檢索 | `test_chunker_json`、`test_utils` 切分；pipeline 查 ChromaDB | 原有 | 通過 |
| TC-R08 | 封存撤銷共享、刪除清乾淨 | docs `test_tc18_*` | 原有 | 通過 |
| TC-R09 | prompt/citations 不含他人內容 | rag `test_tc07_*` | 原有 | 通過 |
| TC-R10 | chunk、citations、[DONE]，訊息保存 | rag `test_tc08_*`；`stream.test.ts` | 原有 | 通過 |
| TC-R11 | strict prompt、逾時 error 後 DONE | rag `test_tc09_*`、`test_tc22_*`；srs 限流案例 | 原有＋新增 | 通過 |
| TC-R12 | 全文與條列摘要各產生一次，重開都取得回 | srs `test_tc_r12_summary_streams_and_can_be_retrieved`、`test_tc_r12_full_and_bullet_summaries_both_retrievable` | 新增＋人工 | 單一摘要產生與取回通過；兩類同時取回預期失敗（xfail，見 6.1）；品質待人工 |
| TC-R13 | 四個不同選項；5 題答對 3 題得 0.6，錯題本記錄兩題 | learning `test_tc11_*`；srs `test_tc24_invalid_questions_are_dropped` | 原有＋新增 | 通過 |
| TC-R14 | 評分 5、5、4、1，忘記重設 1 天（細項見 4.4） | learning `test_tc10_flashcard_review_updates_sm2_schedule` | 原有 | 通過 |
| TC-R15 | 展開只新增所選分支、其他不變、重開可讀 | `test_mindmap_tree.py`；srs `test_tc_r15_expand_only_appends_to_selected_branch` | 原有＋新增 | 通過；真實生成內容待人工 |
| TC-R16 | 筆記增刪改查、匯出限所選文件、他人不可讀 | notes 全部；srs `test_tc_r16_note_export_limited_to_selected_document` | 原有＋新增 | 通過 |
| TC-R17 | 重登後紀錄與學習目標仍在 | learning `test_tc12_*`；srs `test_tc_r17_learning_goal_*` | 原有＋新增 | 通過 |
| TC-R18 | 學生不能建課、無效碼、重複加入、擁有者不能被移除 | courses `test_tc13_*`；srs `test_tc_r18_course_owner_cannot_be_removed` | 原有＋新增 | 通過 |
| TC-R19 | 取消共享、離課、封存後失權 | courses `test_tc06_*`、`test_tc14_*`；docs `test_tc18_*` | 原有 | 通過 |
| TC-R20 | 草稿不可見、提交保存、求助限本人與教職員、內部備註不給學生看 | courses `test_tc15_*`；srs 通知案例、`test_tc_r20_internal_help_notes_hidden_from_students` | 原有＋新增 | 通過 |
| TC-R21 | 開放、截止、次數限制；題庫審核；進度依權限 | srs `test_tc_r21_course_quiz_question_bank_and_progress`、`test_tc_r21_course_quiz_window_and_attempt_limit` | 新增 | 通過 |
| TC-R22 | 後台設定套用、稽核、學生拒絕 | auth `test_tc16_*`；`test_llm_config`；srs `test_tc_r22_*` | 原有＋新增 | 通過 |
| TC-R23 | 只匯出/清除本人資料、下載 24 小時、30 日清除 | learning `test_tc17_*`；srs `test_tc_r23_export_link_expires_after_24_hours` | 原有＋新增 | 通過 |
| TC-R24 | 任務可取回、越權生成派送前拒絕 | learning `test_tc19_*`；`generation.test.tsx` | 原有 | 通過 |
| TC-R25 | WebSocket 換證重連、舊連線不干擾、登出不重連 | `ws.test.ts` | 原有 | 通過 |
| TC-R26 | 分段 UTF-8、401 有限重試、非 JSON 錯誤 | `stream.test.ts`、`api.test.ts` | 原有 | 通過 |
| TC-R27 | /health/live、CI 前後端檢查 | auth `test_liveness`；srs `test_tc_nfr05_*` | 原有＋新增 | 通過；Compose 實機健康檢查待人工 |
| TC-R28 | 切換模型、逾時、額度用盡 | `test_llm_config`、`test_cost_service`（U-16 ~ U-22）；srs `test_tc_r28_fallback_*` | 原有＋新增 | 通過 |

### 4.4 閃卡細項 TC-R14-01 ~ TC-R14-10（附錄 A R14.01 ~ R14.10、B.5）

| 編號 | 驗收重點 | 對應測試 | 狀態 | 結果 |
|------|---------|---------|------|------|
| TC-R14-01 | 未選 400、越權 404、數量 0/51 回 422、個人與課程教材都能建任務 | srs `test_tc_r14_01_flashcard_job_document_selection_and_count`；learning `test_tc19_generation_jobs_reject_foreign_documents_before_dispatch` | 原有＋新增 | 通過 |
| TC-R14-02 | 依任務編號取回進度，成功更新、失敗顯示原因 | learning `test_tc19_*`；`generation.test.tsx`（F-11 ~ F-16） | 原有 | 通過；瀏覽器離頁再回來待人工 |
| TC-R14-03 | 缺一面略過、整批無效回報、來源不超出所選教材 | srs `test_tc24_five_flashcards_saved_and_invalid_ones_rejected`；`test_learning_service` `test_save_flashcards_preserves_allowed_multi_doc_source` | 原有＋新增 | 通過 |
| TC-R14-04 | 手動建卡、編輯正反面與頁碼、單筆與批次刪除 | srs `test_tc_r14_04_owner_can_edit_and_delete_cards`；`FlashcardsPage.test.tsx` batch delete | 新增 | 通過 |
| TC-R14-05 | 錯題轉卡：原題為正面、答案與解析為背面、只取本人指定測驗的錯題 | srs `test_tc_r14_05_wrong_answers_become_flashcards` | 新增 | 通過 |
| TC-R14-06 | 翻面前看不到答案與評分；忘記/普通/熟悉＝1/3/5；quality=6 回 422 | `FlashcardsPage.test.tsx` 兩個案例；learning `test_tc10_flashcards_are_private_to_owner` | 原有＋新增 | 通過 |
| TC-R14-07 | 5、5、4、1 → 1、6、16、1 日；係數不低於 1.3 | learning `test_tc10_flashcard_review_updates_sm2_schedule`；srs `test_tc_r14_07_ease_factor_never_below_1_3` | 原有＋新增 | 通過 |
| TC-R14-08 | 今日只列到期卡，評分後計數更新，重登保留排程 | `FlashcardsPage.test.tsx` today's review；learning `test_tc12_*` | 原有＋新增 | 通過 |
| TC-R14-09 | 他人看不到、越權 404、訪客評分 401 | learning `test_tc10_flashcards_are_private_to_owner`、`test_tc12_*` | 原有 | 通過 |
| TC-R14-10 | 同一張卡存兩次只留一筆，重整後顯示已存 | srs `test_tc_r14_10_saving_same_card_to_notes_keeps_one`；`FlashcardsPage.test.tsx` saved once | 新增 | 通過 |

### 4.5 非功能驗收案例 TC-NFR01 ~ TC-NFR08（附錄 B.6）

| 編號 | 情境 | 對應測試 | 狀態 | 結果 |
|------|------|---------|------|------|
| TC-NFR01 | 私人資料不外洩、非管理員不得用管理 API | docs TC-05、rag TC-07、auth admin、srs LA-STR-001 | 原有＋新增 | 通過，測試中洩漏數 0 |
| TC-NFR02 | LLM 逾時 SSE error 後結束、WS 舊連線不干擾 | rag `test_tc22_*`；`ws.test.ts` | 原有 | 通過 |
| TC-NFR03 | 重整後取回同一任務與結果 | learning `test_tc19_*`；`generation.test.tsx` | 原有 | 通過 |
| TC-NFR04 | 50 MB＋1 byte、500 MB 配額、100 頁 | srs `test_tc_nfr04_*`（4 個） | 新增 | 通過（上限調小測邊界）；截斷沒有提示 |
| TC-NFR05 | push/PR 觸發 CI、/health/live | srs `test_tc_nfr05_*`；auth `test_liveness` | 新增 | 通過；Actions 實際執行看 push 後紀錄 |
| TC-NFR06 | 20 次 API P95 ≤ 1 秒、AI 首段 P95 ≤ 5 秒 | srs `test_tc_nfr06_reference_latency_in_test_env` | 新增＋人工 | 測試環境（假 LLM、本機 SQLite）通過；不能當正式驗收 |
| TC-NFR07 | 5 名首次使用者 4 人 10 分鐘內完成 | — | 人工 | 未執行 |
| TC-NFR08 | Chrome、Edge、Android Chrome 核心流程 | — | 人工 | 未執行 |

### 4.6 統計

| | 條數 |
|---|---:|
| 規格書測試需求合計 | 97 |
| 12/17 以前已有自動化測試（含部分涵蓋） | 56 |
| 現在有自動化測試（含部分涵蓋） | 78 |
| 只能人工（真實 AI、部署、真人操作） | 13 |
| 測試紀錄格式要求，由本報告滿足 | 6 |
| 測出缺陷、要改功能程式才會通過（xfail） | 3（TC-R06-B、TC-24 重複卡片、TC-R12 兩類摘要） |

### 4.7 新舊版規格書的差異

上一版對照的是《LearnAI_SRS_需求規格書_精緻版》（87 條）。期末整合版主要改了這些地方，測試和本表已跟著調整：

1. 新增閃卡細項 R14.01 ~ R14.10 與 TC-R14-01 ~ TC-R14-10（+10 條）。
2. 附錄 A 的驗收條件寫得更具體，例如 R12 兩類摘要都要取得回、R18 擁有者不能被移除、R20 內部備註、R21 開放/截止/次數、R23 下載 24 小時，都補了測試。
3. UI-PER-001 和 UI-PER-002 的內容對調。
4. QA-STR-001 改成依 TC-R、TC-NFR、閃卡 10 項和 TC-R06-B 驗收。
5. TC-R13 的預期從「錯題為 1、3」改成「記錄兩題錯題」。
6. 沒有刪掉任何編號，效能與品質門檻數字沒變。

## 5. 執行結果摘要

2026-12-18 在同一台機器上（第 1 節環境）執行。

| | 測試數 | 通過 | 預期失敗（xfail） | 失敗 |
|---|---:|---:|---:|---:|
| 後端（pytest） | 160（12/17 的 124 + 新增 36） | 157 | 3 | 0 |
| 前端（Vitest） | 82（12/17 的 74 + 新增 8） | 82 | 0 | 0 |
| **合計** | **242** | **239** | **3** | **0** |

除了 3 個標成 xfail 的已知缺陷（見 6.1），其他全部通過。後端連跑 3 次、前端連跑 3 次結果相同。`ruff check`、`tsc --noEmit`、`npm run build` 也都通過。xfail 設成 strict：哪天功能修好、測試開始通過，pytest 會提醒把標記拿掉。

### 覆蓋率

後端：

| 模組 | 12/17 前 | 12/17 | 12/18 |
|------|---:|---:|---:|
| `services/ocr_service.py` | 29% | 100% | 100% |
| `tasks/document_tasks.py` | 23% | 91% | 91% |
| `services/mindmap_tree_service.py` | 14% | 63% | 79% |
| `services/cost_service.py` | 26% | 56% | 56% |
| `services/converter.py` | 18% | 54% | 54% |
| `services/learning_service.py` | — | 32% | 52% |
| `services/llm_client.py` | — | 22% | 38% |
| `services/courses_service.py` | — | 22% | 27% |
| `services/admin_service.py` | — | 20% | 23% |
| **後端整體（`app/`）** | **47%** | **53%** | **58%** |

`admin_service`、`courses_service` 還是偏低，主要是後台統計、批次操作、CSV 匯出這些規格書沒有列測試案例的分支；`converter` 剩下的是要裝 LibreOffice 才跑得到的 Office 轉檔。

前端（範圍：`src/lib`、`src/store`、`LoadingButton`、`StreamingText`；閃卡頁測試不列入範圍）：

| 檔案 | Statements | Branches | Functions | Lines |
|------|---:|---:|---:|---:|
| `lib/api.ts` | 97.63% | 88.29% | 100% | 97.63% |
| `lib/generation.ts` | 90.99% | 81.25% | 100% | 90.99% |
| `lib/stream.ts` | 100% | 96% | 100% | 100% |
| `lib/ws.ts` | 95.23% | 95.65% | 100% | 95.23% |
| `store/auth.ts` | 100% | 100% | 80% | 100% |
| `components/app/LoadingButton.tsx` | 100% | 100% | 100% | 100% |
| `components/app/StreamingText.tsx` | 100% | 91.66% | 100% | 100% |
| **合計** | **96.56%** | **90.14%** | **97.36%** | **96.56%** |

`api.ts` 有一個分支跟執行時間有關，分支覆蓋率每次會在 88.17% ~ 88.29% 之間跳動，測試結果不受影響。

## 6. 發現的問題與結論

### 6.1 測試測出的缺陷（標成 xfail，沒有改功能程式）

1. **TC-R06-B（BUG-C01）**：空白教材切不出任何片段，仍被標成 ready，chunk_count = 0。位置：`backend/app/tasks/document_tasks.py:73-78`，`ready` 寫在 `if chunks` 外面。測試：`test_tc_r06b_blank_markdown_should_not_become_ready`。
2. **TC-24/AI-FNR-007**：AI 生成兩張一模一樣的閃卡，兩張都會存進去。位置：`backend/app/services/learning_service.py` 的 `save_flashcards` 沒有去重。測試：`test_tc24_duplicate_flashcards_are_not_saved_twice`。
3. **TC-R12**：全文和條列摘要會互相覆蓋。兩種摘要都存成同一種 `summary`，`GET /summary/{doc_id}` 只回最新一份，先產生全文、再產生條列，全文就拿不回來了。位置：`backend/app/routers/summary.py` 的 `get_summary`（`latest_artifact(..., "summary")` 不分種類）。測試：`test_tc_r12_full_and_bullet_summaries_both_retrievable`。

### 6.2 規格書有寫、但目前程式做不到，沒有寫測試

1. **超過 100 頁時的提示**（BE-PER-001、TC-NFR04）：PDF 超過頁數上限會直接截斷（`converter.py:125`），有測試確認截斷，但使用者看不到「已截斷」的提示，要改程式才測得到。
2. **生成數量不足時說明**（AI-STR-001、TC-24）：要 5 題只生成 3 題時，會直接存 3 題，沒有回報不足，要改程式才測得到。
3. **登出後舊 refresh token**（TC-R02）：登出會清掉 cookie，測試確認清掉後無法 refresh；但伺服端沒有撤銷 token，事先複製下來的 refresh token 在到期前仍可用。新版規格書明寫「登出時撤銷更新憑證」，目前只算部分符合。

### 6.3 沒辦法自動化、留給人工驗收

| 項目 | 原因 |
|------|------|
| AI-PER-001/002、TC-20 關鍵詞、TC-21、TC-23、TC-08 真實 5 題 | 要真的 Vision/Embedding/Chat 模型和標記好的教材 |
| LA-PER-001、TC-NFR06 正式量測 | 要固定的部署環境；測試裡的數字是本機假 LLM，只能參考 |
| LA-PER-002、QA-PER-002、TC-25 的 10 分鐘、TC-28 的 60 分鐘 | 要實際部署和 GitHub Actions 的執行紀錄 |
| TC-25 失敗阻擋合併 | 要在 GitHub 設 branch protection，不是程式 |
| TC-26 ~ TC-30 | 整體走查、錯誤追蹤流程、乾淨部署、備份還原、手冊彩排 |
| TC-NFR07、TC-NFR08、UI-STR-001 窄螢幕 | 要真人操作和實體瀏覽器、手機 |
| TC-03、TC-R06 的 PPTX/DOCX 真實轉檔 | 測試機沒有 LibreOffice，OCR 也是假的 |

### 6.4 其他小問題（12/17 記下的，沒有變）

1. FastAPI 的 `@app.on_event("startup")` 已經被標成 deprecated（`app/main.py`），建議改成 lifespan。
2. `HTTP_413_REQUEST_ENTITY_TOO_LARGE` 在新版 Starlette 也是 deprecated（`document_service.py` 上傳大小檢查），建議改用 `HTTP_413_CONTENT_TOO_LARGE`。

### 6.5 結論

期末整合版的 97 條測試需求裡，78 條有自動化測試（12/17 時是 56 條），13 條只能人工，6 條是測試紀錄格式要求。自動化的部分除了 3 個已知缺陷外全部通過。剩下的工作是人工驗收（真實 AI 品質、部署、效能、易用性、相容性），以及決定要不要修 6.1、6.2 的問題。

## 7. 實際測試輸出（節錄）

後端（2026-12-18）：

```text
$ pytest --cov -v
platform darwin -- Python 3.12.12, pytest-9.2.0, pluggy-1.7.0
tests/test_srs_requirements.py::test_la_str_001_teacher_and_two_students_end_to_end PASSED
tests/test_srs_requirements.py::test_tc_r06b_blank_markdown_should_not_become_ready XFAIL
tests/test_srs_requirements.py::test_tc_r12_summary_streams_and_can_be_retrieved PASSED
tests/test_srs_requirements.py::test_tc24_duplicate_flashcards_are_not_saved_twice XFAIL
tests/test_srs_requirements.py::test_tc_r21_course_quiz_question_bank_and_progress PASSED
tests/test_srs_requirements.py::test_tc_r14_01_flashcard_job_document_selection_and_count PASSED
tests/test_srs_requirements.py::test_tc_r14_04_owner_can_edit_and_delete_cards PASSED
tests/test_srs_requirements.py::test_tc_r14_05_wrong_answers_become_flashcards PASSED
tests/test_srs_requirements.py::test_tc_r14_07_ease_factor_never_below_1_3 PASSED
tests/test_srs_requirements.py::test_tc_r14_10_saving_same_card_to_notes_keeps_one PASSED
tests/test_srs_requirements.py::test_tc_r15_expand_only_appends_to_selected_branch PASSED
tests/test_srs_requirements.py::test_tc_r16_note_export_limited_to_selected_document PASSED
tests/test_srs_requirements.py::test_tc_r18_course_owner_cannot_be_removed PASSED
tests/test_srs_requirements.py::test_tc_r20_internal_help_notes_hidden_from_students PASSED
tests/test_srs_requirements.py::test_tc_r21_course_quiz_window_and_attempt_limit PASSED
tests/test_srs_requirements.py::test_tc_r23_export_link_expires_after_24_hours PASSED
tests/test_srs_requirements.py::test_tc_r12_full_and_bullet_summaries_both_retrievable XFAIL
...
TOTAL                                   5873   2457    58%
======================= 157 passed, 3 xfailed in 42.86s ========================
```

前端（2026-12-18）：

```text
$ npm run coverage
 RUN  v3.2.7
      Coverage enabled with v8
 ✓ src/lib/ws.test.ts (11 tests)
 ✓ src/lib/stream.test.ts (15 tests)
 ✓ src/lib/api.test.ts (20 tests)
 ✓ src/lib/upload.test.ts (10 tests)
 ✓ src/store/auth.test.ts (7 tests)
 ✓ src/lib/generation.test.tsx (6 tests)
 ✓ src/components/app/components.test.tsx (6 tests)
 ✓ src/pages/FlashcardsPage.test.tsx (7 tests)

 Test Files  8 passed (8)
      Tests  82 passed (82)

All files          |   96.56 |    90.14 |   97.36 |   96.56 |
```
