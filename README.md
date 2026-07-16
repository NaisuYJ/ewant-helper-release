# ewant-helper

`ewant-helper` 是一個本機工具，用來自動擷取 ewant 課程資料，整理影片、逐字稿、測驗內容，並可選擇性產生本機「答案建議」。

使用注意事項：

- 不自動提交答案。
- 不操作 ewant 作答頁完成作答。
- 不覆蓋 `quiz_navigation_qa.json`。
- AI 產生內容一律視為「答案建議」，仍需人工確認。

## 懶人包啟用方法

### 第一次使用

```powershell
cd <下載後的 ewant-helper-release 資料夾>
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe build_week_content.py --help
```

### 設定 OpenAI API Key

需要轉錄音訊或使用 AI 解題時，請建立 `.env`：

```powershell
Copy-Item .env.example .env
notepad .env
```

### 設定 config.json

請先編輯 `config.json`，填入真實的 `course_url` 和 `course_name`。

### 第一次登入 ewant

第一次使用需要讓 Playwright 儲存登入狀態：

```powershell
.\.venv\Scripts\python.exe run_weekly.py --login
```

流程：

1. 瀏覽器會自動開啟 ewant。
2. 如果網頁打開後出現「管理者專用」登入畫面，請先按下紅色方框標示的 ewant 按鈕，跳轉到一般登入畫面。
3. 請手動登入，必要時完成驗證。
4. <span style="color:red"><strong>登入完成後，請回到 PowerShell 按 Enter。</strong></span>
5. 登入狀態會儲存在 `data/session/storage_state.json`。

### 跑完整流程（含 AI 答案建議與輔助點選檢查）

完整流程會抓資料、轉錄、擷取測驗、AI 解題，並用 dry-run 檢查 AI 答案會對應到哪些頁面選項。

執行前請先確認 `config.json` 已經填入真實的 `course_url` 和 `course_name`，不能保留 `PASTE_EWANT_COURSE_MAP_URL_HERE` 或 `PASTE_FULL_COURSE_NAME_HERE`。

<span style="color:red"><strong>重要：執行此命令後將自動化執行，途中會自動開啟視窗且擷取內容，不須手動操作干擾。</strong></span>

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --apply-dry-run --apply-require-confirm
```

確認 dry-run 結果合理後，才使用實際輔助點選版。每個測驗填完後會暫停，請在瀏覽器中手動按「下一步」、手動完成作答並看到分數頁，再回到 PowerShell 按 Enter：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --no-apply-dry-run --apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit
```

如果已確認 dry-run 結果穩定，且不想每題都輸入 `y`，可以使用不逐題確認版：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --no-apply-dry-run --no-apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit
```

<span style="color:red"><strong>不逐題確認版會直接點選匹配成功的選項；仍不會自動按「下一步」或「完成作答」。每個測驗都需要你手動提交，看到分數頁後回到 PowerShell 按 Enter，程式才會讀取分數並繼續下一個測驗。</strong></span>

<span style="color:red"><strong>逐題確認版只會在你確認後點選選項；程式不會自動提交答案。每個測驗手動提交後，程式會讀取分數並寫入 log。</strong></span>

## 詳細版使用方法

以下是較完整的操作說明，適合需要了解每個設定與輸出位置時參考。

## 第一次啟動（PowerShell）

第一次使用時，請先建立虛擬環境 `.venv`。

```powershell
cd <下載後的 ewant-helper-release 資料夾>
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m playwright install chromium
.\.venv\Scripts\python.exe build_week_content.py --help
```

PowerShell 不能使用：

```powershell
.\.venv\Scripts\activate
```

如果你想啟用虛擬環境，請使用：

```powershell
.\.venv\Scripts\Activate.ps1
```

如果 PowerShell 擋下執行權限，可改用：

```powershell
powershell -ExecutionPolicy Bypass -File .\.venv\Scripts\Activate.ps1
```

啟用後可以直接執行：

```powershell
python build_week_content.py --help
```

如果不想啟用虛擬環境，也可以一直使用：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --help
```

## 設定 OpenAI API Key

需要轉錄音訊或使用 AI 解題時，請建立 `.env`：

```powershell
Copy-Item .env.example .env
notepad .env
```

內容範例：

```text
OPENAI_API_KEY=你的 API key
OPENAI_MODEL=gpt-5.6-terra
```

`.env` 是私密檔案，請不要分享給他人。

## 設定 config.json

請編輯 `config.json`：

```json
{
  "ewant_url": "https://www.ewant.org/?redirect=0",
  "course_url": "貼上課程地圖頁面的網址",
  "course_name": "完整課程名稱",
  "output_dir": "data/courses",
  "session_dir": "data/session",
  "session_file": "storage_state.json",
  "headless": false
}
```

### 如何取得 course_url 與 course_name

先在 ewant 課程列表手動點入「進入課程」。

![進入課程示意圖](docs/images/course-entry-v2.svg)

進入課程後，點選左側選單中的「課程地圖」。

![課程地圖選單示意圖](docs/images/course-map-menu-v2.svg)

進入課程地圖後，把瀏覽器網址列的網址貼到 `course_url`。

`course_name` 請直接完整複製 ewant 顯示的課程名稱，例如：

```text
生成式AI輔助的Python物理模擬實驗（SOS計畫2026）
```

## 第一次登入 ewant

第一次使用需要讓 Playwright 儲存登入狀態：

```powershell
.\.venv\Scripts\python.exe run_weekly.py --login
```

如果你還沒設定 `course_url`，這個指令會先開啟 ewant 首頁讓你登入。登入完成後，請再回來設定 `config.json` 的 `course_url` 和 `course_name`，否則無法抓課程資料。

流程：

1. 瀏覽器會自動開啟 ewant。
2. 如果網頁打開後出現「管理者專用」登入畫面，請先按下紅色方框標示的 ewant 按鈕，跳轉到一般登入畫面。
3. 請手動登入，必要時完成驗證。
4. <span style="color:red"><strong>登入完成後，請回到 PowerShell 按 Enter。</strong></span>
5. 登入狀態會儲存在 `data/session/storage_state.json`。

![管理者專用登入頁，請點擊紅框內的 ewant 按鈕](docs/images/ewant-general-login-v2.svg)


## 跑完整流程（含 AI 答案建議與輔助點選檢查）

這是最常用的完整指令，會抓課程內容、影片逐字稿、檢查並按下該週可用的「標記為完成」按鈕、擷取測驗導覽 QA、產生答案建議，並用 dry-run 檢查 AI 答案會對應到哪些頁面選項。

### 完整流程：抓資料、轉錄、擷取測驗、AI 解題、輔助點選檢查

適合從頭取得某週內容，並在最後產生答案建議與輔助點選檢查紀錄。

執行前請先確認 `config.json` 已經填入真實的 `course_url` 和 `course_name`，不能保留 `PASTE_EWANT_COURSE_MAP_URL_HERE` 或 `PASTE_FULL_COURSE_NAME_HERE`。

<span style="color:red"><strong>重要：執行此命令後將自動化執行，途中會自動開啟視窗且擷取內容，不須手動操作干擾。</strong></span>

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --apply-dry-run --apply-require-confirm
```

確認 dry-run 結果合理後，才使用實際輔助點選版。每個測驗填完後會暫停，請在瀏覽器中手動按「下一步」、手動完成作答並看到分數頁，再回到 PowerShell 按 Enter：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --no-apply-dry-run --apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit
```

如果已確認 dry-run 結果穩定，且不想每題都輸入 `y`，可以使用不逐題確認版：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --no-apply-dry-run --no-apply-require-confirm --apply-pause-after-each-quiz --apply-read-score-after-submit
```

<span style="color:red"><strong>不逐題確認版會直接點選匹配成功的選項；仍不會自動按「下一步」或「完成作答」。每個測驗都需要你手動提交，看到分數頁後回到 PowerShell 按 Enter，程式才會讀取分數並繼續下一個測驗。</strong></span>

<span style="color:red"><strong>逐題確認版只會在你確認後點選選項；程式不會自動提交答案。每個測驗手動提交後，程式會讀取分數並寫入 log。</strong></span>

輸出位置：

```text
data\courses\[course]\week-[date]\content\第一週\
```

解題總索引：

```text
data\courses\[course]\week-[date]\content\第一週\quiz_answers_index.md
```

各測驗答案：

```text
content\第一週\某單元\quiz_navigation_qa\某測驗\
  quiz_navigation_qa.json
  quiz_answers.md
  quiz_answers.json
```

如果題目頁含有圖片，工具會把題目區塊截圖保存在同一個測驗資料夾的 `images\` 內，並在 AI 解題時一併提供給支援圖片輸入的模型判讀。

如果已經抓過課程地圖與內容，只想用既有資料重新解題：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --skip-fetch --skip-video-sources --skip-quizzes --skip-transcribe --solve-quizzes --quiz-solver ai --quiz-output-format both --apply-quiz-answers --apply-dry-run --apply-require-confirm
```

## 答案建議輔助點選

這個功能會根據 `quiz_answers.json` 開啟測驗頁，嘗試比對 AI 答案建議與頁面選項。

<span style="color:red"><strong>此功能不會自動提交答案，也不會點擊「提交」、「送出」、「完成作答」、「全部提交並完成」等按鈕。實際提交仍需人工檢查後手動完成。</strong></span>

先 dry-run 檢查會點選哪些選項：

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --dry-run
```

確認 dry-run 結果合理後，啟用輔助點選：

```powershell
.\.venv\Scripts\python.exe apply_quiz_answers.py --week-keyword "第一週" --no-dry-run --require-confirm --pause-after-each-quiz --read-score-after-submit
```

非 dry-run 時，每題點選前都會顯示 AI 建議答案、信心分數與理由，並要求輸入 `y` 才會點選。匹配不唯一或信心不足時會標記為 `needs_manual_review`。

每個測驗填完後，PowerShell 會提示你：

```text
已自動填寫本測驗答案。若要繳交，請在瀏覽器中手動按下一步、完成作答，並確認完成作答。
提交完成並看到成績頁後，回到 PowerShell 按 Enter。
```

你手動提交並按 Enter 後，程式會讀取目前頁面的分數，寫入 log，然後才繼續下一個測驗。

輔助點選紀錄會輸出在：

```text
content\第一週\apply_quiz_answers_log.md
content\第一週\apply_quiz_answers_log.json
```

如果只想建立課程內容，不解題：

```powershell
.\.venv\Scripts\python.exe build_week_content.py --week-keyword "第一週" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300 --run-quiz-navigation-qa --capture-question-pages
```

## 答案建議輸出位置

每個測驗資料夾會輸出：

```text
content\第一週\某單元\quiz_navigation_qa\某測驗\
  quiz_navigation_qa.json
  quiz_answers.md
  quiz_answers.json
```

週次總索引會輸出：

```text
content\第一週\quiz_answers_index.md
```

可以用這個指令快速找出答案檔：

```powershell
Get-ChildItem data\courses -Recurse -Filter quiz_answers.md
```

## 常用參數說明

- `--week-keyword`：指定週次關鍵字，例如 `"第一週"`、`"第二週"`。
- `--skip-fetch`：不重新進 ewant 抓課程地圖，使用既有資料。
- `--skip-video-sources`：略過影片來源擷取。
- `--skip-mark-complete`：略過自動按下該週活動的「標記為完成」按鈕。
- `--skip-quizzes`：略過測驗首頁擷取。
- `--skip-transcribe`：略過影片逐字稿產生。
- `--allow-audio-download`：允許下載 YouTube 音訊再轉錄。
- `--skip-captions`：跳過 YouTube 字幕查詢，直接下載音訊轉錄；目前此課程影片沒有 YouTube 字幕，建議加上。
- `--engine openai|whisper`：指定轉錄引擎。
- `--model`：指定轉錄模型，例如 `gpt-4o-mini-transcribe`。
- `--language zh`：指定轉錄語言為中文。
- `--chunk-seconds`：長音訊切段秒數，常用 `300`。
- `--run-quiz-navigation-qa`：執行測驗導覽 QA 擷取。
- `--capture-question-pages`：擷取題目頁內容，解題時建議加上。
- `--solve-quizzes`：啟用本機答案建議產生。
- `--quiz-solver local|ai`：`local` 使用逐字稿檢索規則，`ai` 使用 OpenAI 輔助解題。
- `--quiz-ai-model`：覆蓋 `.env` 裡的 `OPENAI_MODEL`。
- `--quiz-evidence-count`：每題提供給解題器的逐字稿證據數量，預設 `5`。
- `--quiz-output-format markdown|json|both`：答案輸出格式，預設 `both`。
- `--apply-quiz-answers`：啟用答案建議輔助點選。
- `--apply-dry-run` / `--no-apply-dry-run`：是否只模擬點選；預設 `--apply-dry-run`。
- `--apply-require-confirm` / `--no-apply-require-confirm`：實際點選時是否逐題確認；預設 `--apply-require-confirm`。
- `--apply-pause-after-each-quiz` / `--no-apply-pause-after-each-quiz`：每個測驗填完後是否暫停等待使用者手動提交；預設啟用。
- `--apply-read-score-after-submit` / `--no-apply-read-score-after-submit`：使用者手動提交並按 Enter 後是否讀取分數；預設啟用。

## 單獨操作指令

只抓課程地圖：

```powershell
.\.venv\Scripts\python.exe run_weekly.py --weekly
```

只抓第一週影片來源：

```powershell
.\.venv\Scripts\python.exe inspect_week_videos.py --week-keyword "第一週" --wait-ms 1200
```

只轉錄影片來源：

```powershell
.\.venv\Scripts\python.exe transcribe_youtube.py --sources-json "data\courses\sos-python-physics-ai-2026\week-2026-07-15\video_sources.json" --allow-audio-download --skip-captions --engine openai --model gpt-4o-mini-transcribe --language zh --chunk-seconds 300
```

只抓測驗首頁：

```powershell
.\.venv\Scripts\python.exe inspect_week_quizzes.py --week-keyword "第一週"
```

只檢查並標記某週活動完成：

```powershell
.\.venv\Scripts\python.exe mark_week_complete.py --week-keyword "第一週"
```

只跑測驗導覽 QA：

```powershell
.\.venv\Scripts\python.exe qa_quiz_navigation.py --week-keyword "第一週" --capture-question-pages
```

建立測驗學習輔助包：

```powershell
.\.venv\Scripts\python.exe build_quiz_study_packet.py --quiz-json "測驗資料夾\quiz_navigation_qa.json" --section-dir "content\第一週\單元資料夾"
```

## 常見錯誤

### `.\.venv\Scripts\activate` 無法辨識

PowerShell 的啟用檔是 `Activate.ps1`，不是 `activate`。

也請先確認你已經建立虛擬環境：

```powershell
python -m venv .venv
```

### `No week output folder found`

通常是使用了 `--skip-fetch`，但本機還沒有任何週次資料。

解法：第一次請不要加 `--skip-fetch`，或先執行：

```powershell
.\.venv\Scripts\python.exe run_weekly.py --weekly
```

### YouTube 轉錄出現 `HTTP Error 403: Forbidden`

這通常是 YouTube 暫時阻擋該影片的音訊下載，或本機的 `yt-dlp` 需要更新。

目前完整流程會自動略過該影片、保留失敗原因，並繼續處理其他影片與測驗。失敗紀錄會出現在該影片資料夾的 `transcript.md` / `transcript.json`。

若很多影片都失敗，可先更新套件後再重跑：

```powershell
.\.venv\Scripts\python.exe -m pip install -U yt-dlp
```

如果想恢復「優先抓 YouTube 字幕，沒有字幕才下載音訊」的模式，執行完整流程時可移除 `--skip-captions`。

### 沒有產生答案檔

請確認：

- 指令有加 `--solve-quizzes`。
- 測驗導覽有加 `--capture-question-pages`。
- 同單元底下有 `transcript.json`。
- `.env` 裡有 `OPENAI_API_KEY`。
- `quiz_navigation_qa.json` 內真的有題目內容。
