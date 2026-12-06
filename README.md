# 視界微聽 EcoVision — 穿戴式無障礙視覺解碼與語意過濾系統

**視界微聽 EcoVision** 是一套基於 **ESP32-S3** 與 **Grove Vision AI Module V2** 開發的邊緣視覺穿戴式輔助系統。本專案旨在解決傳統手機掃描 QR Code 步驟繁瑣（拿出、解鎖、開啟相機、對焦、點擊連結、閱讀重點）的痛點，並協助視障者及弱勢族群在無需雙手操作手機的情況下，即時擷取環境中的 QR Code 資訊，透過雲端 **Gemini AI** 萃取網頁精簡重點，並結合 **Edge-TTS 語音朗讀**直接播報給使用者。

---

## 目錄
- [一、 系統整體資料流架構](#一-系統整體資料流架構)
- [二、 硬體核心配置](#二-硬體核心配置)
- [三、 軟體與韌體模組解析](#三-軟體與韌體模組解析)
- [四、 專案檔案結構說明](#四-專案檔案結構說明)
- [五、 環境建置與操作使用說明](#五-環境建置與操作使用說明)

---

## 一、 系統整體資料流架構

```text
[模型訓練階段] Python 合成資料集 (run.py) ──▶ 訓練 Grove Vision AI V2 偵測模型 (.tflite)
                                                           │
[邊緣端運作]   Grove Vision AI V2 (邊緣 NPU 偵測 QR Code 座標與擷取畫面)
                      │ (921600 bps 高速 UART / 5ms 超時斷幀)
               XIAO ESP32-S3 (Base64解碼 ➔ ROI智慧裁剪 ➔ 灰階JPEG壓縮)
                      │ (BLE MTU 512 動態分包與 ACK 滑動視窗流控)
[接收端處理]   Python 藍牙接收端 (雙引擎四階段解碼 zxing-cpp / OpenCV ➔ 寫入 SQLite)
                      │
               Python GUI 檢視器 (Gemini URL Context 網頁摘要 ➔ Edge-TTS 語音朗讀 ➔ CSV 匯出)
```

---

## 二、 硬體核心配置

* **AI 視覺推論模組**：**Seeed Studio Grove Vision AI Module V2**（搭載 Himax WiseEye2 HX6538 雙核 Arm Cortex-M55 與 Arm Ethos-U55 MicroNPU，負責低功耗即時偵測 QR Code 邊界框位置）。
* **主控與無線通訊核心**：**Seeed Studio XIAO ESP32-S3**（雙核 240MHz 處理器、內建 8MB PSRAM 與 BLE 5.0，透過背部 7-Pin 排針與視覺模組無線材直插疊加，負責影像局部裁剪與低功耗藍牙傳輸）。

---

## 三、 軟體與韌體模組解析

### 1. 模型訓練與前處理模組（`素材產生/run.py`）
* **功能定位**：由於市面缺乏適用於 Grove Vision AI Module V2 的現成 QR Code 偵測模型，此腳本用於在本地端自動合成 1,000 張多樣化的訓練樣本。
* **核心技術與實作細節**：
  * **影像合成與變形（OpenCV / NumPy）**：讀取 `backgrounds/` 與 `qrcodes/` 圖庫，統一底圖為 `224x224` 規格，並對 QR Code 進行隨機縮放（佔畫面 15%~40%）、隨機旋轉（-30° 至 +30°）以及隨機位置貼合。
  * **環境干擾模擬**：隨機調整合成影像的亮度（`alpha: 0.7~1.3`）、對比度（`beta: -30~30`）並以 60% 機率加入高斯模糊（`3x3` 或 `5x5` 核心），模擬真實穿戴環境中的晃動與光線變化。
  * **COCO 格式自動標註**：在貼合的同時自動計算邊界框（Bounding Box）座標與面積，生成標準 `annotations.json`（含隨機 35 碼英數 `original_id`）並與圖片一併打包為 `dataset.zip`（完成後自動清理暫存目錄），可直接匯入平台訓練出 `x1000偵測模型.tflite`。

### 2. 邊緣端韌體模組（`esp32/src/main.cpp`）
* **功能定位**：作為系統的運算與通訊中樞，負責初始化視覺模組參數、發送推論指令、解析回傳的 JSON 與影像，並透過 BLE 將裁剪後的局部圖片傳送至接收端。
* **核心技術與實作細節**：
  * **PSRAM 記憶體管理與雙核任務架構**：利用 ESP32-S3 內建 8MB PSRAM 分配大容量的序列埠接收緩衝區（`PARSE_BUF_SIZE = 640x480`）、Base64 解碼區與裁剪畫布；搭配 `128KB` UART Rx 緩衝區與 **5 毫秒（`5000µs`）超時斷幀機制**，透過 FreeRTOS 建立獨立背景任務（`ImageProcessorTask`，綁定 Core 1）搭配二進位訊號量（Semaphore），確保序列埠接收與影像解碼互不阻塞。
  * **視覺模組參數自動初始化**：開機後自動輪詢 `AT+STAT?` 確認模組就緒，並發送 `AT+SENSOR=1,1,2`、`AT+TSCORE=80`（信心度門檻 80%）與 `AT+TIOU=50` 設定偵測參數。
  * **ROI 智慧裁剪與位元組對齊（TJPGD）**：解析視覺模組回傳的 `boxes` 座標後，向外擴展 `15px` 安全邊距（Padding），並將寬高強制對齊為 **4 的倍數**、起始座標對齊偶數，避免 `fmt2jpg` 壓縮時發生跨距錯位（Stride Mismatch）。透過 `tjpgd` 進行局部區域解碼並轉為單通道灰階 JPEG（品質 90），大幅縮小無線傳輸資料量（若未抓到有效邊界框則自動降級為 `480x480` 全圖保護模式）。
  * **BLE 雙通道、MTU 動態協商與流控機制**：建立名為 `XIAO-ESP32-S3` 的 BLE 服務（協商最大 `MTU 512`，單包有效負載動態調整為 `MTU - 3` Bytes），將裁剪後的 JPEG 加上 `0xAA 0xBB`（含 4 Bytes 圖片長度）檔頭與 `0xCC 0xDD` 檔尾分段發送。每傳送 4 個封包便等待接收端回傳 `"ACK"` 確認訊號（附帶 `150ms` 逾時防死鎖機制），並支援接收 `CMD+QR:OK` / `CMD+QR:FAIL` 狀態指令以動態控制下一次觸發推論的冷卻節奏。
* **輔助除錯工具（`esp32/src/tast.cpp.txt`）**：開發階段使用的 UART 高速透傳橋接程式。透過 `HardwareSerial(1)` 連接視覺模組（TX 43 / RX 44），將電腦端 USB（`Serial`）與視覺模組雙向皆設為 **`921600 bps`（`SERIAL_8N1`）**，並各配置 **32KB（`32768` Bytes）** 接收緩衝區。程式啟動時會自動清空雙向殘留緩衝雜訊，並於主迴圈採用分塊讀寫（視覺模組端單次上限 512 Bytes、電腦端單次上限 128 Bytes），用於直接測試 `AT` 指令集。

### 3. 接收端解碼與應用模組（`QRCode設備端測試/`）
* **BLE 影像接收與雙引擎四階段解碼服務（`ble_qr_receiver.py`）**：
  * **非同步封包重組（Bleak）**：透過 `asyncio` 與 `bleak` 監聽 `CHAR_IMG` 特徵值，依據檔頭 `struct.unpack('>I', ...)` 長度資訊累積封包，每滿 4 包透過 `CHAR_RX` 回傳 `ACK` 訊號進行流量控制，並在解碼完成後回傳 `CMD+QR:OK` 或 `CMD+QR:FAIL` 通知 ESP32。
  * **雙引擎四階段增強解碼管線**：針對穿戴裝置移動時產生的低解析度、低對比糊化影像，依序執行四道關卡（每關皆優先使用高容錯率的 **`zxing-cpp`**，失敗再切換至 **OpenCV `QRCodeDetector`**）：
    1. **第 1 關（原圖）**：直接對原始灰階圖進行雙引擎解碼。
    2. **第 2 關（3倍放大+銳化）**：使用 `INTER_LANCZOS4` 放大 3 倍並結合高斯模糊執行 Unsharp Mask 銳化。
    3. **第 3 關（Otsu二值化）**：套用大津法（Otsu）全域自動二值化，修正畫面整體灰暗問題。
    4. **第 4 關（自適應二值化）**：套用高斯自適應局部二值化（`blockSize=41, C=5`），克服環境光影不均。
  * **智慧歸檔與 SQLite 紀錄**：所有掃描結果（含成功/失敗狀態、觸發解碼階段或失敗原因）皆寫入 `qr_records.db`。若在 60 秒內重複掃描相同網址，系統會自動將圖片歸檔至同一個時間戳記資料夾。
* **資料庫檢視器、Gemini 網頁摘要與語音朗讀系統（`export_report.py`）**：
  * **資料管理與同網址堆疊（Tkinter Treeview）**：支援即時關鍵字搜尋、狀態篩選（全部/成功/失敗）、欄位排序、`Ctrl+A` 全選批量刪除、ID 重新連續編號，並預設開啟「📂 同網址堆疊」模式將重複掃描的相同連結折疊為階層群組。
  * **Gemini URL Context 網頁摘要**：程式自動讀取同目錄 `.env` 檔案中的 API 金鑰，選取包含網址的紀錄後啟動背景執行緒呼叫 **Google Gemini API** 並啟用 `url_context` 工具，直接讀取目標網頁內容並生成適合語音播報的繁體中文重點概要，自動回寫至 SQLite 資料庫永久保存。
  * **Edge-TTS 無障礙語音朗讀**：內建微軟 **`edge-tts`** 語音合成引擎（預設採用 `zh-TW-HsiaoChenNeural` 台灣女聲），透過 Windows 內建 `winmm.dll` MCI 介面即時播放或停止朗讀 AI 摘要內容，滿足視障與無障礙使用需求。
  * **一鍵匯出報表**：支援將包含掃描時間、狀態、解碼階段、AI 網頁概要與圖片路徑的完整紀錄匯出為 UTF-8 BOM（`utf-8-sig`）編碼的 CSV 報表，確保 Excel 開啟不亂碼。

---

## 四、 專案檔案結構說明

本專案依據開發流程與執行環境，劃分為**模型訓練素材生成**、**ESP32 邊緣韌體（PlatformIO 架構）**，以及**電腦端整合接收與分析系統**三大資料夾：

```text
├── 素材產生/                         # 【模型訓練與前處理模組】
│   ├── backgrounds/                 # 存放各類真實場景背景圖片 (.jpg / .png / .jpeg)
│   ├── qrcodes/                     # 存放原始 QR Code 圖片 (.jpg / .png / .jpeg)
│   ├── run.py                       # 自動化合成 1000 張影像與生成 COCO 標註檔腳本
│   ├── dataset.zip                  # 執行 run.py 後輸出的標準訓練壓縮包
│   └── x1000偵測模型.tflite          # 訓練完成並導出供 Grove Vision AI V2 使用的模型檔
│
├── esp32/                           # 【邊緣硬體韌體模組 (PlatformIO 專案)】
│   ├── .pio/                        # PlatformIO 編譯暫存與相依函式庫目錄
│   ├── .vscode/                     # VS Code 專案環境設定檔
│   ├── include/                     # 專案標頭檔目錄
│   ├── lib/                         # 外部函式庫目錄
│   ├── src/
│   │   ├── main.cpp                 # 主程式：雙核 ROI 智慧裁剪、MTU 512 BLE 分包與流控韌體
│   │   └── tast.cpp.txt             # 測試備份：921600 bps 硬體序列埠高速橋接測試碼
│   ├── test/                        # 單元測試目錄
│   ├── .gitignore                   # ESP32 子專案 Git 忽略清單
│   └── platformio.ini               # PlatformIO 開發板環境、PSRAM 與依賴套件設定檔
│
├── QRCode設備端測試/                 # 【電腦端整合 BLE 接收、Gemini AI 摘要與語音系統】
│   ├── failed_images/               # (自動生成) 解碼失敗或掉包的圖片（附帶失敗原因標籤）
│   ├── scanned_images/              # (自動生成) 成功解碼的圖片（依時間與內容自動分資料夾歸檔）
│   ├── .env                         # (需自行建立) 存放 GEMINI_API_KEY 的本地私密設定檔
│   ├── qr_scanner_app.py            # 【主要執行檔】整合版主程式：背景 BLE 接收解碼 + GUI 檢視器與 AI 朗讀
│   ├── ble_qr_receiver.py           # (舊版備用) 獨立執行之純命令列藍牙接收與解碼腳本
│   ├── export_report.py             # (舊版備用) 獨立執行之資料庫檢視器與 AI 摘要工具
│   └── qr_records.db                # (自動生成) SQLite 掃描歷史紀錄資料庫
│
├── .gitignore                       # 根目錄 Git 版本控制忽略清單（排除 .env 金鑰檔與本地資料庫/圖片）
└── README.md                        # 專案技術架構與操作說明文件
```

---

## 五、 環境建置與操作使用說明

### 階段 1：生成訓練素材與部署模型（選用）
若需重新擴充或訓練 Grove Vision AI Module V2 的偵測模型，請進入 `素材產生/` 目錄操作：
1. **準備素材**：確認 `backgrounds/` 與 `qrcodes/` 資料夾內已放入對應的 `.jpg`、`.png` 或 `.jpeg` 圖片。
2. **安裝依賴套件**：
   ```bash
   pip install opencv-python numpy
   ```
3. **執行合成腳本**：
   ```bash
   cd 素材產生
   python run.py
   ```
4. **部署模型**：腳本執行完畢後會自動打包產出 `dataset.zip`（內含 `images/` 與 `annotations.json`）。可直接導入官方訓練平台產出模型並部署至 Grove Vision AI Module V2。

---

### 階段 2：ESP32-S3 韌體編譯與燒錄（PlatformIO）
1. **硬體組裝**：將 **Grove Vision AI Module V2** 透過雙排 7-Pin 排針直接疊加插接於 **Seeed Studio XIAO ESP32-S3** 背部（確認 TX 腳位為 43、RX 腳位為 44）。
2. **編譯與燒錄設定**：
   * 使用 VS Code 開啟 `esp32/` 資料夾（需安裝 **PlatformIO IDE** 擴充套件）。
   * 確認 `platformio.ini` 中已啟用 **OPI PSRAM** 支援，並包含 `NimBLE-Arduino`（2.x 版本）與 `ArduinoJson` 函式庫。
   * 點擊 PlatformIO 工具列的 **Upload（上傳）** 將 `src/main.cpp` 燒錄至開發板（若需單獨測試序列埠透傳，可將 `src/tast.cpp.txt` 改名為 `.cpp` 並暫時排除 `main.cpp` 後編譯，測試時需將序列埠鮑率設為 `921600`）。
3. **硬體啟動確認**：開啟 Serial Monitor（主程式鮑率 `115200`），確認依序顯示：
   * `PSRAM 狀態: 啟用`
   * `藍牙廣播已啟動，等待連線...`
   * `Grove Vision AI V2 AI就緒！`
   * `系統就緒！`

---
```

---


### 階段 3：啟動電腦端整合接收與 Gemini AI 分析系統

#### 1. 安裝 Python 執行環境
建議使用 Windows 環境（支援 `winmm.dll` 語音播放）與 Python 3.9 以上版本，安裝通訊、影像解碼、Gemini SDK 與語音合成套件：
```bash
pip install bleak opencv-python numpy zxing-cpp google-genai pillow edge-tts
```

#### 2. 設定 Gemini API 金鑰（透過 `.env` 設定檔）
為避免 API 金鑰寫死在程式碼中導致外洩，程式採用讀取同目錄 `.env` 檔案的方式管理金鑰：
1. 進入 `QRCode設備端測試/` 資料夾，建立一個名為 **`.env`** 的純文字檔案（UTF-8 編碼）。
2. 在檔案內填入您的 Google Gemini API 金鑰（等號兩側請勿留空格）：
   ```env
   GEMINI_API_KEY=您的_GEMINI_API_KEY
   ```
3. 啟動程式時會自動優先讀取此 `.env` 檔案中的金鑰（若無 `.env` 才會嘗試讀取系統環境變數）。

#### 3. 啟動整合主程式（建議方式）
開啟電腦藍牙功能，進入 `QRCode設備端測試/` 目錄並啟動整合主程式 **`qr_scanner_app.py`**，即可同時進行背景藍牙接收、即時影像解碼與圖形化資料庫管理：
```bash
cd QRCode設備端測試
python qr_scanner_app.py
```
* **自動化藍牙連線與即時更新**：視窗啟動後，背景服務會自動搜尋並連線至 `XIAO-ESP32-S3`，頂部狀態列將顯示即時連線與封包接收進度；每次掃描解碼完成並寫入 `qr_records.db` 後，左側資料表格會**自動即時刷新**。
* **介面核心操作**：
  * **篩選與堆疊**：頂部工具列支援關鍵字搜尋、狀態篩選（全部/成功/失敗），並可勾選「📂 同內容堆疊」折疊重複掃描的相同紀錄。
  * **生成 AI 摘要與朗讀**：點選左側表格中任一筆成功解碼的紀錄（支援網頁連結或純文字內容），點擊右側面板的 **「✨ 生成 AI 概要」**，系統將透過 Gemini 讀取網頁或分析文字並產出繁體中文重點摘要；點擊 **「🔊 朗讀概要」** 即可透過台灣女聲語音即時播報。
  * **資料維護與匯出**：支援 `Ctrl+A` 全選與批量刪除（可選擇是否同步清理硬碟圖片）、點擊「🔢 重排 ID」整理連續編號，或點擊「📊 匯出 CSV」產生報表。

> **💡 備註**：資料夾內的 `ble_qr_receiver.py` 與 `export_report.py` 為早期分離架構版本，保留供除錯或單獨測試使用；日常操作直接執行 **`qr_scanner_app.py`** 即可完整涵蓋兩者功能。