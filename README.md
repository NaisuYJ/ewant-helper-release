# ewant-helper

`ewant-helper` 是一個 ewant 課程學習輔助工具，可以自動整理課程內容、下載影片音訊並轉錄、擷取測驗題目、產生 AI 答案建議，並在使用者確認下輔助點選答案。

本工具不會自動提交測驗。使用者仍需人工檢查答案，並在 ewant 網頁中手動按「下一步」、「完成作答」與確認完成作答。

## 我該用哪個版本？

如果你只是想使用工具，請下載 **GUI Windows 發布版**：

- 不需要安裝 Python。
- 不需要建立 `.venv`。
- 不需要執行 `pip install`。
- 解壓縮後雙擊 `ewant-helper.exe`。

如果你想修改程式、看原始碼，或用 PowerShell 指令控制每個步驟，才使用 **CLI / 原始碼版**。

| 版本 | 適合對象 | 使用方式 |
| --- | --- | --- |
| GUI Windows 發布版 | 一般使用者 | 從 GitHub Releases 下載 zip，解壓縮後雙擊 `ewant-helper.exe` |
| CLI / 原始碼版 | 進階使用者或想改程式的人 | clone repo 後建立 `.venv`、安裝套件、用 PowerShell 執行指令 |

## GUI Windows 發布版快速開始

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

5. 不要只複製單一 exe。請保留整個 `ewant-helper` 資料夾，否則瀏覽器自動化、轉錄與內部執行器可能無法運作。

GUI 發布版不需要你手動建立 `.venv`，也不需要手動安裝 Playwright 或 Python 套件。

## GUI 操作流程

### 1. 填寫基本設定

在 GUI 中填入：

- `course_url`：ewant 課程頁網址，例如 `https://cou08.ewant.org/course/view.php?id=242`。
- `course_name`：完整課程名稱，例如 `生成式AI輔助的Python物理模擬實驗（SOS計畫2026）`。
- OpenAI API Key：需要音訊轉錄與 AI 解題時才需要。
- AI 服務：可用選單選 `OpenAI`、`DeepSeek`、`Google Gemini` 或 `Custom`。
- 解題模型：會依 AI 服務顯示常用模型，也可以手動輸入其他模型名稱。
- AI Base URL：選擇 AI 服務後會自動帶入；只有 `Custom` 通常需要手動修改。
- AI API 類型：選擇 AI 服務後會自動帶入；只有 `Custom` 通常需要手動修改。
- 週次：例如 `第一週`、`第二週`。

API Key 會儲存在本機 `.env`，請不要分享這個檔案。

### 2. 第一次登入 ewant

按下 GUI 裡的「第一次登入 ewant」。

瀏覽器會自動開啟 ewant。請手動登入，必要時完成驗證。登入成功後，程式會偵測頁面上的「嗨，使用者名稱」並自動儲存登入狀態。

如果網頁打開後出現「管理者專用」登入畫面，請先按下紅色方框標示的 ewant 按鈕，跳轉到一般登入畫面。

![管理者專用登入頁，請點擊紅框內的 ewant 按鈕](docs/images/ewant-general-login-v2.svg)

登入狀態會儲存在：

```text
data\session\storage_state.json
```

### 3. 開始完整流程

GUI 預設會執行完整流程：

1. 抓取課程資料。
2. 擷取影片來源。
3. 下載影片音訊並轉錄。
4. 擷取測驗首頁。
5. 擷取測驗題目頁。
6. 自動標記該週可手動完成的活動。
7. AI 解題並產生答案建議。
8. 輔助點選答案。
9. 等待你在瀏覽器中手動提交測驗。
10. 自動偵測成績頁並讀取分數。

輔助點選只會點選答案選項，不會點「下一步」、「完成作答」或任何提交按鈕。

### 4. 測驗填完後要做什麼？

當工具填完某個測驗後，請在瀏覽器中人工檢查答案，接著手動操作：

1. 按「下一步」。
2. 按「完成作答」。
3. 彈出確認視窗後，再次按「完成作答」。
4. 看到成績頁後，程式會自動讀取分數並繼續下一個測驗。

你不需要回到 PowerShell 按 Enter。

## 如何取得 course_url 與 course_name

先在 ewant 課程列表手動點入「進入課程」。

![進入課程示意圖](docs/images/course-entry-v2.svg)

進入課程後，點選左側選單中的「課程地圖」。

![課程地圖選單示意圖](docs/images/course-map-menu-v2.svg)

`course_url` 可以填 ewant 課程頁網址，例如：

```text
https://cou08.ewant.org/course/view.php?id=242
```

`course_name` 請直接完整複製 ewant 顯示的課程名稱，例如：

```text
生成式AI輔助的Python物理模擬實驗（SOS計畫2026）
```

## CLI / 原始碼版使用方式

以下內容是進階使用方式。一般使用者建議使用 GUI Windows 發布版。

### 1. 下載原始碼

```powershell
git clone https://github.com/NaisuYJ/ewant-helper-release.git
cd ewant-helper-release
```

### 2. 建立 Python 環境

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe build_week_content.py --help
```

### 3. 設定 OpenAI API Key

```powershell
Copy-Item .env.example .env
notepad .env
```

`.env` 範例：

```text
OPENAI_API_KEY=你的 API key
OPENAI_MODEL=gpt-4.1-mini
OPENAI_BASE_URL=https://api.openai.com/v1
AI_API_TYPE=openai_responses
```

如果要改用 DeepSeek，請使用 DeepSeek API key，並改成 Chat Completions 相容模式：

```text
OPENAI_API_KEY=你的 DeepSeek API key
OPENAI_MODEL=deepseek-v4-flash
OPENAI_BASE_URL=https://api.deepseek.com
AI_API_TYPE=openai_chat
```

`AI_API_TYPE` 可填：

- `openai_responses`：預設值，使用 OpenAI Responses API。
- `openai_chat`：使用 OpenAI-compatible `/chat/completions`，適合 DeepSeek、Groq、OpenRouter 等服務。
- `gemini`：使用 Google Gemini API，適合 Google AI Studio 取得的 Gemini API key。

簡單來說：

| AI 服務 | AI API 類型 | Base URL | 常用解題模型 |
| --- | --- | --- | --- |
| OpenAI | `openai_responses` | `https://api.openai.com/v1` | `gpt-4.1-mini` |
| DeepSeek | `openai_chat` | `https://api.deepseek.com` | `deepseek-v4-flash` |
| Google Gemini | `gemini` | `https://generativelanguage.googleapis.com/v1beta` | `gemini-3.1-flash-lite` |

如果你使用 GUI 版，通常只需要選「AI 服務」，`AI API 類型` 和 `AI Base URL` 會自動帶入。只有選 `Custom` 時，才需要自己手動調整。

DeepSeek 適合文字題解題；若題目有圖片，請確認所選模型支援圖片輸入。

如果要改用 Google Gemini，請使用 Google AI Studio 的 API key：

```text
OPENAI_API_KEY=你的 Google AI API key
GEMINI_API_KEY=你的 Google AI API key
OPENAI_MODEL=gemini-3.5-flash
OPENAI_BASE_URL=https://generativelanguage.googleapis.com/v1beta
AI_API_TYPE=gemini
```

GUI 版可以在「AI 服務」選擇 `Google Gemini`，再在「解題模型」選 `gemini-3.1-flash-lite`。Google AI API key 可直接填在「OpenAI API Key」欄位。

如果想使用免費 AI API，可以優先申請 Google AI Studio 的 Gemini API key。參考影片教學：

```text
https://www.youtube.com/watch?v=ztS4gurSt9U
```

### 4. 設定 config.json

請編輯 `config.json`，填入真實的課程資訊：

```json
{
  "ewant_url": "https://www.ewant.org/?redirect=0",
  "course_url": "https://cou08.ewant.org/course/view.php?id=242",
  "course_name": "生成式AI輔助的Python物理模擬實驗（SOS計畫2026）",
  "target_course_name": "生成式AI輔助的Python物理模擬實驗（SOS計畫2026）",
  "output_dir": "data/courses",
  "session_dir": "data/session",
  "session_file": "storage_state.json",
  "headless": false
}
```

### 5. 第一次登入

```powershell
.\.venv\Scripts\python.exe run_weekly.py --login
```

瀏覽器開啟後請手動登入。登入完成後，程式會自動偵測登入狀態並儲存 session。

### 6. 啟動 GUI 原始碼版

```powershell
.\.venv\Scripts\python.exe gui_app.py
```

## CLI 常用指令

### 完整流程：抓資料、轉錄、擷取測驗、AI 解題、輔助點選

執行前請先確認 `config.json` 已經填入真實的 `course_url` 和 `course_name`。

重要：執行此命令後將自動化執行，途中會自動開啟視窗並擷取內容，不須手動操作干擾。每個測驗填完後，請在瀏覽器中人工檢查並手動提交。

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --no-apply-dry-run --no-apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit
```

### 先模擬輔助點選，不真的點答案

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --apply-dry-run --apply-require-confirm
```

### 只抓資料、轉錄、擷取測驗、AI 解題，不輔助點選

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both
```

### 已經抓過資料，只重新解題

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --skip-fetch --skip-video-sources --skip-quizzes --skip-transcribe --solve-quizzes --quiz-solver ai --quiz-output-format both
```

### 只做輔助點選

先模擬：

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --dry-run
```

實際輔助點選：

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --no-dry-run --no-require-confirm --pause-after-each-quiz --read-score-after-submit
```

## 常用功能說明

- 抓取課程資料：進入 ewant 課程，讀取課程地圖與週次內容。
- 擷取影片來源：找出該週影片與 YouTube ID。
- 下載音訊轉錄：直接下載影片音訊，使用 OpenAI 轉成逐字稿。
- 擷取測驗：擷取測驗首頁、題目頁與選項內容。
- 擷取圖片題：題目含圖片時，保存題目區塊截圖供 AI 判讀。
- 自動標記完成：若該週活動有「標記為完成」按鈕，會先標記完成，避免測驗被鎖住。
- AI 解題：根據逐字稿與題目產生答案建議、理由、信心分數與 evidence。
- 輔助點選答案：根據答案建議比對頁面選項並點選。
- 手動提交：使用者人工檢查後，在 ewant 頁面手動提交。
- 自動偵測分數：提交後工具偵測成績頁並記錄分數。

## 輸出位置

主要資料：

```text
data\courses\[course]\week-[date]\
```

逐字稿：

```text
content\第一週\某單元\某影片\transcript.md
content\第一週\某單元\某影片\transcript.json
```

測驗題目：

```text
content\第一週\某單元\quiz_navigation_qa\某測驗\quiz_navigation_qa.json
```

AI 答案建議：

```text
content\第一週\某單元\quiz_navigation_qa\某測驗\quiz_answers.md
content\第一週\某單元\quiz_navigation_qa\某測驗\quiz_answers.json
```

週次答案索引：

```text
content\第一週\quiz_answers_index.md
```

輔助點選與分數紀錄：

```text
content\第一週\apply_quiz_answers_log.md
content\第一週\apply_quiz_answers_log.json
```

## 安全提醒

- 本工具不會自動提交測驗。
- AI 答案只是答案建議，仍需人工確認。
- 使用者必須自行檢查答案，並在 ewant 網頁中手動提交。
- 不要分享 `.env`。
- 不要分享 `data\session`，裡面可能包含登入狀態。
- 不要分享 `data\courses`，裡面可能包含課程內容、題目、答案建議與個人操作紀錄。

## 疑難排解

### GUI 打不開或一閃而過

請確認你是從完整解壓縮後的 `ewant-helper` 資料夾中開啟 `ewant-helper.exe`，不是只複製單一 exe。

### 找不到登入狀態

請先執行 GUI 裡的「第一次登入 ewant」，或 CLI：

```powershell
.\.venv\Scripts\python.exe run_weekly.py --login
```

### `No week output folder found`

通常是第一次使用卻勾選或指定了「跳過重新抓課程資料」。第一次請先完整抓取課程資料。

### 找不到影片或測驗

請確認：

- `course_url` 是正確的 ewant 課程頁。
- `course_name` 和 ewant 顯示的課程名稱一致。
- `--week-keyword` 對應課程地圖裡的週次文字，例如 `第一週`、`第二週`。
- 已成功登入 ewant。

### YouTube 音訊下載失敗

這通常是 YouTube 暫時阻擋下載，或本機套件需要更新。CLI 原始碼版可嘗試：

```powershell
.\.venv\Scripts\python.exe -m pip install -U yt-dlp
```

GUI 發布版若遇到大量影片下載失敗，請下載新版 Release。

### 沒有產生答案檔

請確認：

- 已設定 OpenAI API Key。
- 已啟用 AI 解題。
- 測驗題目已成功擷取。
- 同單元底下有逐字稿。
- 題目內容不是被 ewant 鎖住或尚未開放。
