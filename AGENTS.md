# 美食推薦整合器 (Food Recommendation Aggregator) - 系統開發規格與協作指引 (AGENTS.md)

本文件定義「美食推薦整合器」的系統架構、資料規範、工作流程與各代理人（Agent）/ 模組的角色職責，作為開發與執行的最高準則。

---

## 1. 專案目標與使用場景 (Project Overview)

### 1.1 核心目標
建立一個能將社群平台（Instagram / Threads）美食貼文轉化為結構化資訊的整合工具。使用者透過終端機輸入貼文連結與複製的內文，系統運用 LLM 自動萃取關鍵資訊，生成手機直覺可開的 Google Maps 導航連結，並自動更新或輸出具有地區分類篩選功能的 `index.html` 響應式網頁。

### 1.2 輸入與輸出規格
* **輸入**：
  1. 貼文來源網址（Instagram 或 Threads 連結，支援 `threads.net` 與 `threads.com`）。
  2. 貼文複製之內文文字（使用者直接貼上貼文正文，Threads 建議一併附上關鍵留言）。
  3. （選配）貼文附帶之圖片截圖（例如 Google Maps 地標截圖、店家看板或菜單照片），支援多模態辨識。
* **輸出**：
  1. 結構化資料庫：`data/restaurants.json`。
  2. 前端展示網頁：`index.html`（具備現代化 UI、兩段式縣市/行政區分類標籤、營業星期篩選、關鍵字搜尋、營業時間顯示、手機 RWD 卡片、直開 Google Maps App）。

---

## 2. 系統架構與資料流 (Architecture & Pipeline)

```mermaid
flowchart TD
    CLI["1. 終端互動輸入模組<br>(CLI Ingestion: 文字 + 選配截圖)"] --> LLM["2. 多模態 LLM 結構化萃取模組<br>(Extractor Agent + Search/Places 補全)"]
    LLM --> Enrich["3. 資料正規化與地圖模組<br>(Enrichment & Geo Agent)"]
    Enrich --> DB["4. 資料持久化模組<br>(data/restaurants.json)"]
    DB --> Render["5. 靜態網頁生成模組<br>(HTML Generator Agent)"]
    Render --> Web["6. 產出 index.html<br>(兩段式地區篩選、營業星期篩選與地圖連結)"]
```

---

## 3. 資料結構規格 (Data Schema)

儲存於 `data/restaurants.json` 中的單筆餐廳資料格式必須遵循以下 JSON Schema：

```json
{
  "id": "rest_20261116_001",
  "name": "富霸王豬腳",
  "city": "台北市",
  "district": "中山區",
  "address": "台北市中山區南京東路二段115巷20號",
  "opening_hours": "11:00-20:00（週日、週一公休）",
  "recommended_dishes": [
    "腿庫飯",
    "魯肉飯",
    "筍絲"
  ],
  "price_range": "NT$ 100 - 250",
  "post_url": "https://www.threads.net/@example/post/xxxxxx",
  "source_platform": "threads",
  "google_maps_url": "https://www.google.com/maps/search/?api=1&query=%E5%AF%8C%E9%9C%B8%E7%8E%8B%E8%B1%AC%E8%85%B3+%E5%8F%B0%E5%8C%97%E5%B8%82%E4%B8%AD%E5%B1%B1%E5%8D%80%E5%8D%97%E4%BA%AC%E6%9D%B1%E8%B7%AF%E4%BA%8C%E6%AE%B5115%E5%85%B720%E8%99%9F",
  "raw_content": "這家真的台北最強豬腳...",
  "notes": "排隊名店，建議中午早點去",
  "created_at": "2026-11-16T22:30:00+08:00"
}
```

### 欄位規範說明：
* `city`：縣市名（如「台北市」、「新北市」、「台中市」、「台南市」等）。
* `district`：行政區或鄉鎮市區（如「大安區」、「西區」）。若貼文無詳細區域名，填寫「其他」或根據地址推斷。
* `google_maps_url`：必須使用官方 Universal URL 格式：
  `https://www.google.com/maps/search/?api=1&query={urlencoded_query}`
  其中 `{urlencoded_query}` 應為 `urllib.parse.quote(f"{name} {address}")`。
* `opening_hours`：營業時間與公休日（例如 `"17:30-21:30（週一、二公休）"`）。若貼文未提及，系統可透過 Google Places API 或 Gemini Search Grounding 自動補全；若仍無法確認則填入 `"未註明（請點選地圖查看最新營業時間）"`。
* `price_range`：若貼文無提及價位，填寫 `"未註明（依現場菜單為準）"`。
* `recommended_dishes`：陣列，萃取貼文推薦之具體品項名稱。

---

## 4. 代理人與模組職責劃分 (Module & Agent Roles)

### 4.1 CLI Ingestion Module (`main.py`)
* **職責**：
  * 啟動互動式命令列界面，引導使用者依序輸入貼文網址與貼文內文；亦支援 `--url`、`--file` 與選配 `--image`（地圖/菜單截圖路徑）參數執行。
  * 支援多行文字輸入（例如輸入 `EOF` 或連續按兩次 Enter 確認）。
  * 簡易前置檢查（驗證 URL 格式並相容 Instagram、`threads.net` 與 `threads.com`）。

### 4.2 LLM Extractor Agent (`extractor.py`)
* **職責**：
  * 調用多模態 LLM（Google Gemini 2.5 Flash）進行非結構化文字剖析；若附帶地圖或菜單截圖，同步辨識圖片中的店名、品項價格與打烊時間。
  * 規範輸出使用 JSON 格式（Structured Outputs），防止自由發揮造成解析失敗。
  * 內建缺漏自動補全（`enrich_missing_place_info`）：當貼文未提及地址或營業時間時，優先使用 Google Places API (New)（若有設定 `GOOGLE_MAPS_API_KEY`），否則自動使用 Gemini Google Search Grounding 查詢補全。
* **Prompt 指引**：
  * 扮演專業的美食資訊架構師。
  * 嚴格從貼文與截圖中找出：店名、詳細地址、城市、行政區、營業時間與公休日、推薦品項清單、價格資訊與心得備註。
  * 若貼文只寫「在xx捷運站附近」而無具體地址，需將地標/捷運站帶入地址欄位並註明。

### 4.3 Enrichment & Storage Module (`storage.py`)
* **職責**：
  * 產生唯一時間戳 ID，並進行資料正規化（包含「臺→台」縣市異體字統一、清除貼文連結中的 `utm_source` 等追蹤參數）。
  * 組合並以 URL 編碼產出標準 Google Maps Universal Search 連結（若 Places API 回傳精準連結則優先採用）。
  * 讀取現有的 `data/restaurants.json`，進行增量寫入（依正規化後之 `post_url` 判斷是否重複更新）。
  * 維護資料寫入的交易安全與備份。

### 4.4 Web Generator Agent (`generator.py`)
* **職責**：
  * 讀取 `data/restaurants.json` 並產生獨立可離線瀏覽的 `index.html`。
  * 使用現代美觀的 CSS 框架（如 CDN 引入 Tailwind CSS 或內嵌式 CSS，無需複雜前端編譯環境）。
* **UI/UX 規範**：
  * **兩段式地區篩選 (Two-Tier Filter Tabs)**：
    * 第一層僅列出「全部」與各「縣市」標籤（如：全部、台南市、高雄市...），避免標籤列過長。
    * 點選指定縣市後，下方動態展開第二層「行政區」子標籤（如：全區、中西區、永康區...），點擊即時過濾顯示；選回「全部」時自動收合。
  * **關鍵字搜尋與營業星期篩選 (Search Bar & Weekday Filter)**：
    * 支援店名、餐點品項、地址、營業時間即時搜尋（純前端 JavaScript 實作）。
    * 搜尋欄附帶星期點選方塊列（全選、一～日），預設全選；點選特定星期後自動解析 `opening_hours` 排除該星期公休的餐廳，只顯示有營業的店家。
  * **美食卡片 (Card Layout)**：
    * 店名與來源標籤（IG / Threads）。
    * 詳細地址。
    * 營業時間與公休日（顯示於地址與價位之間）。
    * 價位區間。
    * 推薦餐點 Tag（點擊標籤自動過濾單價或區間價格，僅以純菜名檢索）。
    * 醒目的「在 Google Maps 中開啟」按鈕（手機點擊喚起 Google Maps App，電腦點擊開新分頁）。
    * 原始貼文連結（點擊返回原文查看照片）。
  * **手機響應式 (Mobile Responsive)**：卡片在手機單欄、平板/電腦多欄網格呈現。

---

## 5. 邊界情況與防呆機制 (Edge Cases & Fallbacks)

| 情境 | 處理策略 |
| :--- | :--- |
| **貼文內文無店名，僅附地圖或菜單截圖** | 透過多模態 LLM 讀取截圖中的店名、看板品項與價目，再結合貼文地標線索與外部查詢補齊完整門牌地址與營業日。 |
| **貼文完全未提供地址或營業時間** | 1. 優先觸發「外部地標資訊補全」（Google Places API 或 Gemini Search Grounding），依「店名 + 縣市」查詢並補齊地址、行政區與營業時間。<br>2. 若仍查無結果，地址填入「貼文未提及，建議搜尋店名確認」、營業時間填入「未註明（請點選地圖查看最新營業時間）」，Google Maps URL 僅使用 `{店名} {縣市}` 搜尋。 |
| **貼文有多家分店** | 萃取貼文特別指名之分店；若未指名，地址填入「連鎖門市」，地圖 query 採用 `{店名}`。 |
| **貼文無提及價位** | 統一填入 `"未註明（依現場菜單為準）"`，不胡亂猜測。 |
| **重複輸入相同貼文** | 檢查 `post_url` 是否已存在於 `restaurants.json`，若存在則詢問使用者是否更新。 |
| **LLM 回應非合法 JSON** | 設計 Retry 邏輯（最多 2 次），若失敗則記錄錯誤日誌並保留原文供手動檢閱。 |

---

## 6. 建議目錄結構 (File Structure)

```
.
├── AGENTS.md                 # 本系統規格與指引文件
├── requirements.txt          # Python 依賴清單 (google-genai / requests / jinja2 等)
├── main.py                   # 程式入口 (CLI 流程控制)
├── config.py                 # 環境變數與 API Key 設定
├── modules/
│   ├── __init__.py
│   ├── extractor.py          # LLM 結構化剖析模組
│   ├── storage.py            # 資料儲存與 Maps 連結處理
│   └── generator.py          # HTML 靜態網頁渲染器
├── templates/
│   └── index_template.html   # 響應式網頁 HTML 模板 (Jinja2)
├── data/
│   └── restaurants.json      # 核心餐廳資料庫 (JSON 格式)
└── index.html                # 最終生成的公開瀏覽網頁
```

---

## 7. 驗收標準與開發里程碑 (Milestones & Acceptance Criteria)

- [x] **M1: 基礎環境與 CLI 輸入**
  - 使用者能執行 `python main.py`，順暢貼入網址、多行貼文文字，並支援 `--image` 附帶截圖輸入。
- [x] **M2: 多模態 LLM 結構化萃取與外部補全**
  - 給定 IG/Threads 貼文內文（及選配地圖/菜單截圖），能正確辨識店名、推薦品項、價錢、地址、營業時間與縣市區域；缺漏時自動補全。
- [x] **M3: 資料持久化與 Maps 連結驗證**
  - 資料正確寫入 `data/restaurants.json`，並完成縣市異體字正規化與網址參數清理。
  - Google Maps 連結點擊後能精確載入地圖搜尋結果。
- [x] **M4: index.html 渲染與前端互動驗收**
  - 產出的 `index.html` 雙擊即可在瀏覽器打開或部署至 GitHub Pages。
  - 具備兩段式縣市/行政區切換按鈕、營業星期篩選方塊、關鍵字搜尋框、營業時間卡片欄位與響應式排版。
