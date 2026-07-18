# ewant-helper

`ewant-helper` 是 ewant 課程學習輔助工具，可以整理課程內容、擷取影片來源、下載音訊並轉錄、擷取測驗題目、產生 AI 答案建議，並在使用者確認後輔助點選答案。

本工具不會自動提交測驗。AI 答案只是建議，使用者仍需人工確認，並在 ewant 網頁中手動按「下一步」、「完成作答」與確認完成作答。

## 我該用哪個版本？

一般使用者請使用 GUI Windows 發布版：

- 不需要安裝 Python
- 不需要建立 `.venv`
- 不需要執行 `pip install`
- 解壓縮後雙擊 `ewant-helper.exe`

想修改程式或自行開發時，才使用 CLI / 原始碼版。

| 版本 | 適合對象 | 使用方式 |
| --- | --- | --- |
| GUI Windows 發布版 | 一般使用者 | 從 GitHub Releases 下載 zip，解壓縮後雙擊 `ewant-helper.exe` |
| CLI / 原始碼版 | 開發者或進階使用者 | clone repo 後建立 venv、安裝套件、用 PowerShell 執行指令 |

## GUI Windows 版快速開始

1. 到 GitHub Releases 下載：

   ```text
   ewant-helper-gui-onedir-windows.zip
   ```

2. 解壓縮 zip。

3. 進入解壓縮後的資料夾：

   ```text
   ewant-helper
   ```

4. 雙擊：

   ```text
   ewant-helper.exe
   ```

5. 請保留整個 `ewant-helper` 資料夾，不要只複製單一 exe。GUI 版需要同資料夾內的 `ewant-helper-runner.exe`、`_internal`、`ms-playwright`、文件與設定檔。

GUI 發布版不需要建立 `.venv`，也不需要另外安裝 Python 或 Playwright。

## GUI 操作流程

### 1. 初始設定

請在 GUI 左側填寫：

- 課程網址：ewant 課程頁網址，例如 `https://cou08.ewant.org/course/view.php?id=242`
- 課程名稱：課程完整名稱
- AI API Key：OpenAI、DeepSeek 或 Google Gemini 的 API key
- 週次：例如 `第一週`、`第二週`、`第三週`
- 轉錄服務與轉錄模型
- AI 服務與解題模型

API key 會儲存在本機 `.env`。如果 GUI 偵測到 API key 看起來像 `D:\...` 或 `D:/...` 這種本機路徑，會拒絕儲存與執行，避免轉錄或解題全部失敗。

### 2. 第一次登入 ewant

按「第一次登入 ewant」後，瀏覽器會開啟 ewant。請在瀏覽器中手動登入。

登入成功後頁面通常會出現「嗨，使用者名稱」；工具會自動偵測登入完成並儲存登入狀態，不需要回到 PowerShell 按 Enter。

登入狀態儲存在：

```text
data\session\storage_state.json
```

### 3. 預設完整流程

GUI 預設完整流程包含：

- 抓取課程資料
- 快速擷取影片來源
- 直接下載音訊並轉錄
- 擷取測驗首頁與題目頁
- AI 解題
- 產生完整答案檔與純答案檔
- 輔助點選答案
- 等待使用者手動提交
- 自動偵測成績頁並讀取分數

若課程影片都是 YouTube iframe，建議保留「快速擷取影片來源」、「已有影片來源時直接重用」與「影片來源並行數 3」。

### 4. 輔助點選與提交

程式可以輔助點選選擇題答案，但不會提交測驗。

每個測驗的正確流程是：

1. 程式自動點選答案。
2. 使用者在瀏覽器手動按「下一步」。
3. 進入 `summary.php` 確認頁。
4. 使用者手動按「完成作答」。
5. 彈出確認視窗後，使用者再次手動按「完成作答」。
6. 進入成績頁。
7. 程式自動讀取分數並繼續下一個測驗。

程式不需要你回到 PowerShell 按 Enter。

若讀分時剛好遇到頁面跳轉，工具會繼續等待，不會因 `Execution context was destroyed` 這類暫時錯誤立刻判定失敗。

### 5. 開放式題目

遇到文字輸入、上傳檔案、Rich text editor 等非選擇題時，工具預設會跳過該題，不會自動填寫文字答案。

若整份測驗只有開放式題目，工具會跳過等待提交並接續下一個測驗。若同一份測驗中仍有選擇題被點選，工具會等待你手動提交並讀取分數。

## AI 服務差異

| AI 服務 | 用途 | API 類型 | 備註 |
| --- | --- | --- | --- |
| OpenAI | 轉錄、AI 解題 | `openai_responses` | 預設解題模型 `gpt-4.1-mini`，預設轉錄模型 `gpt-4o-mini-transcribe` |
| DeepSeek | AI 解題 | `openai_chat` | 可用於解題，不提供本工具使用的音訊轉錄 API |
| Google Gemini | 轉錄、AI 解題 | `gemini` | 可作為免費或低成本選項，額度與限制依 Google 公告 |
| Local Whisper | 本機轉錄 | `whisper` | 不需要 API key，但需要本機環境支援 |

如果要使用免費 AI API，可以考慮 Google AI Studio / Gemini API。參考影片：

```text
https://www.youtube.com/watch?v=ztS4gurSt9U
```

## 純答案輸出與答案比較

AI 解題會保留原本完整輸出：

```text
quiz_answers.md
quiz_answers.json
```

若啟用「產生純答案檔」，還會產生：

```text
quiz_answers_only_[provider]_[model]_[timestamp].md
quiz_answers_only_[provider]_[model]_[timestamp].json
```

純答案檔只保留每題答案，不包含 evidence、confidence、rationale 或逐字稿片段，方便比較不同 AI 的答案。

比較模式只讀本機 `quiz_answers_only_*.json`：

- 不會開啟 ewant
- 不會點選答案
- 不會提交測驗
- 不會讀取分數
- 不會判斷誰對誰錯，只會標示「答案不一致，建議人工檢查」

如果只有一個 AI 的答案檔，會提示：

```text
只有一個 AI 的答案，無法進行比較。
```

如果所有 AI 答案一致，會顯示：

```text
所有 AI 答案完全一致。
```

比較結果位置：

```text
content\[週次]\quiz_answers_compare_index.md
```

## 輸出位置

GUI 與 CLI 預設輸出到：

```text
data\courses\[course]\week-[date]\
```

常見檔案：

```text
course_map.md
video_sources.json
video_sources.md
transcript.json
quiz_navigation_qa.json
quiz_answers.md
quiz_answers.json
quiz_answers_only_*.json
quiz_answers_compare_index.md
apply_quiz_answers_log.json
apply_quiz_answers_log.md
```

## CLI / 原始碼版

### 安裝

```powershell
git clone https://github.com/NaisuYJ/ewant-helper-release.git
cd ewant-helper-release
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe build_week_content.py --help
```

### 設定

```powershell
Copy-Item .env.example .env
notepad .env
notepad config.json
```

`.env` 範例：

```text
AI_API_KEY=your_ai_api_key_here
TRANSCRIBE_ENGINE=openai
TRANSCRIBE_MODEL=gpt-4o-mini-transcribe
OPENAI_MODEL=gpt-4.1-mini
OPENAI_BASE_URL=https://api.openai.com/v1
AI_API_TYPE=openai_responses
```

### 登入

```powershell
.\.venv\Scripts\python.exe run_weekly.py --login
```

### 完整流程

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --fast-video-source-scan --wait-ms 500 --video-source-workers 3 --reuse-video-sources --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --export-answer-only --answer-only-output-format both --apply-quiz-answers --no-apply-dry-run --no-apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit --apply-skip-open-ended --apply-answer-source quiz_answers
```

### 只換第二個 AI 解題

第一次已取得課程資料與逐字稿後，切換 AI 服務與模型，再執行：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --skip-fetch --skip-video-sources --skip-quizzes --skip-transcribe --solve-quizzes --quiz-solver ai --quiz-output-format both --export-answer-only --answer-only-output-format both
```

### 比較不同 AI 答案

```powershell
.\.venv\Scripts\python.exe compare_quiz_answers.py --week-keyword "第一週"
```

或：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --compare-only
```

### 套用指定 AI 答案

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --no-dry-run --no-require-confirm --pause-after-each-quiz --read-score-after-submit --skip-open-ended --answer-source answer_only_provider --answer-provider gemini --answer-model gemini-3.5-flash
```

若要使用最後一次完整答案：

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --no-dry-run --no-require-confirm --pause-after-each-quiz --read-score-after-submit --skip-open-ended --answer-source quiz_answers
```

## 常用參數

- `--week-keyword`：指定週次，例如 `"第一週"`。
- `--fast-video-source-scan`：快速掃 DOM / HTML 擷取 YouTube iframe。
- `--wait-ms 500`：降低頁面等待時間，加快擷取。
- `--video-source-workers 3`：並行檢查影片頁，建議 3。
- `--reuse-video-sources`：已有完整 `video_sources.json` 時直接重用。
- `--skip-fetch`：不重新抓課程資料。
- `--skip-video-sources`：不重新擷取影片來源。
- `--skip-transcribe`：不重新轉錄影片。
- `--solve-quizzes`：產生 AI 答案建議。
- `--export-answer-only`：額外輸出純答案檔。
- `--compare-only`：只比較本機純答案檔。
- `--apply-quiz-answers`：輔助點選答案，但不提交。
- `--apply-skip-open-ended`：遇到開放式題目時跳過。
- `--apply-read-score-after-submit`：使用者手動提交後自動讀分。

## 安全提醒

- 本工具不會自動提交測驗。
- AI 答案只是建議，請自行確認答案。
- 使用者必須手動按「下一步」、「完成作答」與確認提交。
- `.env`、`data/session`、`data/courses` 不要分享。
- 發布版 zip 不應包含 `.env`、`.venv`、`data`、`.git`。
- 比較答案時，不建議同時啟用輔助點選答案。

## 疑難排解

### GUI 版需要 Python 嗎？

不需要。只有 CLI / 原始碼版需要 Python、venv 與 pip install。

### `ewant-helper.exe` 和 `ewant-helper-runner.exe` 差在哪？

`ewant-helper.exe` 是你要雙擊開啟的 GUI。`ewant-helper-runner.exe` 是 GUI 背後呼叫 CLI 流程用的執行器。兩個都要保留在同一個資料夾。

### 為什麼要保留整個資料夾？

發布版是 onedir 架構，exe 需要同資料夾內的 `_internal`、runner、Playwright 瀏覽器與文件。只複製單一 exe 會導致功能缺失。

### 為什麼沒有產生答案？

常見原因是逐字稿沒有成功產生。請檢查 `transcript.json` 是否為 `audio_transcription_failed`，以及 `.env` 的 `AI_API_KEY` 是否是真正的 API key。

### 為什麼沒有顯示分數？

請確認「自動偵測成績頁並讀取分數」有啟用，且你已在 ewant 手動完成提交。工具會等待成績頁；若頁面跳轉中出現暫時性 Playwright 錯誤，會繼續等待。
