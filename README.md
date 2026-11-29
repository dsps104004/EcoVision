# 視界微聽 EcoVision — 穿戴式無障礙視覺解碼與語意過濾系統

**視界微聽 EcoVision** 是一套基於 **ESP32-S3** 與 **Grove Vision AI Module V2** 開發的邊緣視覺穿戴式輔助系統。本專案旨在解決傳統手機掃描 QR Code 步驟繁瑣（拿出、解鎖、開啟相機、對焦、點擊連結、閱讀重點）的痛點，並協助視障者及弱勢族群在無需雙手操作手機的情況下，即時擷取環境中的 QR Code 資訊並透過本地 AI 萃取精簡重點摘要。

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
                      │ (921600 bps 高速 UART)
               XIAO ESP32-S3 (Base64解碼 ➔ ROI智慧裁剪 ➔ 灰階JPEG壓縮)
                      │ (BLE 低功耗藍牙分包與 ACK 滑動視窗流控)
[接收端處理]   Python 藍牙接收端 (雙引擎解碼 zxing-cpp / OpenCV ➔ 寫入 SQLite)
                      │
               Python GUI 檢視器 (網頁爬蟲 ➔ 本地 Ollama AI 摘要 ➔ CSV 報表匯出)
```

---

## 二、 硬體核心配置

* **AI 視覺推論模組**：**Seeed Studio Grove Vision AI Module V2**（搭載 Himax WiseEye2 HX6538 雙核 Arm Cortex-M55 與 Arm Ethos-U55 MicroNPU，負責低功耗即時偵測 QR Code 邊界框位置）。
* **主控與無線通訊核心**：**Seeed Studio XIAO ESP32-S3**（雙核 240MHz 處理器、內建 8MB PSRAM 與 BLE 5.0，透過背部 7-Pin 排針與視覺模組無線材直插疊加，負責影像裁剪與低功耗藍牙傳輸）。

---

## 三、 軟體與韌體模組解析

### 1. 模型訓練與前處理模組（`素材產生/run.py`）
* **功能定位**：由於市面缺乏適用於 Grove Vision AI Module V2 的現成 QR Code 偵測模型，此腳本用於在本地端自動合成大量多樣化的訓練樣本。
* **核心技術與實作細節**：
  * **影像合成與變形（OpenCV / NumPy）**：讀取 `backgrounds/` 與 `qrcodes/` 圖庫，統一底圖為 `224x224` 規格，並對 QR Code 進行隨機縮放（佔畫面 15%~40%）、隨機旋轉（-30° 至 +30°）以及隨機位置貼合。
  * **環境干擾模擬**：隨機調整合成影像的亮度（`alpha: 0.7~1.3`）、對比度（`beta: -30~30`）並加入高斯模糊（`3x3` 或 `5x5` 核心），模擬真實穿戴環境中的晃動與光線變化。
  * **COCO 格式自動標註**：在貼合的同時自動計算邊界框（Bounding Box）座標與面積，生成標準 `annotations.json` 並與圖片一併打包為 `dataset.zip`，可直接匯入平台訓練出 `x1000偵測模型.tflite`。

### 2. 邊緣端韌體模組（`esp32/src/main.cpp`）
* **功能定位**：作為系統的運算與通訊中樞，負責向視覺模組發送推論指令、解析回傳的 JSON 與影像，並透過 BLE 將裁剪後的局部圖片傳送至接收端。
* **核心技術與實作細節**：
  * **PSRAM 記憶體管理與雙核架構**：利用 ESP32-S3 內建的 8MB PSRAM 分配大容量的序列埠接收緩衝區（`PARSE_BUF_SIZE`）與影像畫布，並透過 FreeRTOS 建立獨立背景任務（`ImageProcessorTask`）搭配二進位訊號量（Semaphore），確保序列埠接收與影像解碼互不阻塞。
  * **ROI 智慧裁剪與位元組對齊（TJPGD）**：解析視覺模組回傳的 `boxes` 座標後，向外擴展 `30px` 安全邊距（Padding），並將寬高強制對齊為 **4 的倍數**、起始座標對齊偶數，避免硬體 JPEG 編碼時發生跨距錯位（Stride Mismatch）。透過 `tjpgd` 進行局部區域解碼並轉為單通道灰階，大幅縮小傳輸資料量。
  * **BLE 雙通道與滑動視窗流控（ACK 機制）**：建立名為 `XIAO-ESP32-S3` 的 BLE 服務，將裁剪後的 JPEG 依 `240 Bytes` 切片發送，並加上 `0xAA 0xBB` 檔頭與 `0xCC 0xDD` 檔尾。每傳送 4 個封包便等待接收端回傳 `"ACK"` 確認訊號（附帶 300ms 逾時防死鎖機制），確保無線傳輸不掉包。
* **輔助除錯工具（`esp32/src/tast.cpp.txt`）**：開發階段使用的 UART 高速透傳程式，將電腦端 USB 與視覺模組序列埠（TX 43 / RX 44）皆設為 `921600 bps` 並配置 32KB 緩衝區，用於直接測試 `AT` 指令集。

### 3. 接收端解碼與應用模組（`QRCode設備端測試/`）
* **BLE 影像接收與雙引擎解碼服務（`ble_qr_receiver.py`）**：
  * **非同步封包重組（Bleak）**：透過 `asyncio` 與 `bleak` 監聽 `CHAR_IMG` 特徵值，依據檔頭長度資訊累積封包，並透過 `CHAR_RX` 回傳 `ACK` 訊號進行流量控制。
  * **雙引擎四階段解碼流程**：針對穿戴裝置移動時產生的低解析度、低對比影像，優先採用高辨識率的 **`zxing-cpp`** 引擎，若失敗則自動切換至 **OpenCV (`QRCodeDetector`)** 進行影像增強後重試。
  * **智慧歸檔與 SQLite 紀錄**：所有掃描結果（含成功與失敗原因、觸發解碼階段）皆寫入 `qr_records.db`。若在 60 秒內重複掃描相同網址，系統會自動將圖片歸檔至同一個時間戳記資料夾。
* **資料庫檢視器與本地 AI 網頁摘要系統（`export_report.py`）**：
  * **資料管理與同網址堆疊（Tkinter Treeview）**：支援即時關鍵字搜尋、狀態篩選（全部/成功/失敗）、欄位排序、ID 重新連續編號，並提供「同網址堆疊」模式折疊重複掃描的相同連結。
  * **非同步網頁爬蟲與本地 LLM 摘要**：選取包含網址的紀錄後，程式會啟動背景執行緒，利用 `requests` 與 `BeautifulSoup` 萃取網頁標題與正文（過濾導覽列與腳本雜訊），接著呼叫本地端 **Ollama API**（預設使用 `qwen2.5:1.5b` 模型），生成 60 至 100 字以內的繁體中文精簡結論並回寫至資料庫。
  * **一鍵匯出報表**：支援將包含掃描時間、解碼階段、圖片路徑與 AI 網頁概要的完整紀錄匯出為 UTF-8 編碼的 CSV 報表。

---

## 四、 專案檔案結構說明

本專案依據開發流程與執行環境，劃分為**模型訓練素材生成**、**ESP32 邊緣韌體（PlatformIO 架構）**，以及**電腦端接收與資料庫管理**三大資料夾：

```text
├── 素材產生/                         # 【模型訓練與前處理模組】
│   ├── backgrounds/                 # 存放各類真實場景背景圖片 (.jpg / .png)
│   ├── qrcodes/                     # 存放原始 QR Code 圖片 (.jpg / .png)
│   ├── run.py                       # 自動化合成影像與生成 COCO 標註檔腳本
│   ├── dataset.zip                  # 執行 run.py 後輸出的標準訓練壓縮包
│   └── x1000偵測模型.tflite          # 訓練完成並導出供 Grove Vision AI V2 使用的模型檔
│
├── esp32/                           # 【邊緣硬體韌體模組 (PlatformIO 專案)】
│   ├── include/                     # 專案標頭檔目錄
│   ├── lib/                         # 外部函式庫目錄
│   ├── src/
│   │   ├── main.cpp                 # 主程式：雙核 ROI 智慧裁剪與 BLE 分包傳輸韌體
│   │   └── tast.cpp.txt             # 測試備份：921600 bps 硬體序列埠高速橋接測試碼
│   ├── test/                        # 單元測試目錄
│   └── platformio.ini               # PlatformIO 開發板環境、PSRAM 與依賴套件設定檔
│
├── QRCode設備端測試/                 # 【電腦端 BLE 接收與本地 AI 摘要系統】
│   ├── ble_qr_receiver.py           # 藍牙 BLE 影像接收、雙引擎解碼與 SQLite 寫入主程式
│   ├── export_report.py             # Tkinter 圖形化資料庫檢視器與本地 Ollama AI 摘要工具
│   ├── qr_records.db                # (自動生成) SQLite 掃描歷史紀錄資料庫
│   ├── scanned_images/              # (自動生成) 成功解碼的圖片（依時間與網址自動分資料夾歸檔）
│   └── failed_images/               # (自動生成) 解碼失敗或掉包的圖片（附帶失敗原因標籤）
│
└── README.md                        # 專案技術架構與操作說明文件
```

---

## 五、 環境建置與操作使用說明

### 階段 1：生成訓練素材與部署模型（選用）
若需重新擴充或訓練 Grove Vision AI Module V2 的偵測模型，請進入 `素材產生/` 目錄操作：
1. **準備素材**：確認 `backgrounds/` 與 `qrcodes/` 資料夾內已放入對應的 `.jpg` 或 `.png` 圖片。
2. **安裝依賴套件**：
   ```bash
   pip install opencv-python numpy
   ```
3. **執行合成腳本**：
   ```bash
   cd 素材產生
   python run.py
   ```
4. **部署模型**：腳本執行完畢後會自動打包產出 `dataset.zip`（內含 `images/` 與 `annotations.json`）。能直接導入官方工具訓練並部署至 Grove Vision AI Module V2。

---

### 階段 2：ESP32-S3 韌體編譯與燒錄（PlatformIO）
1. **硬體組裝**：將 **Grove Vision AI Module V2** 透過雙排 7-Pin 排針直接疊加插接於 **Seeed Studio XIAO ESP32-S3** 背部（確認 TX 腳位為 43、RX 腳位為 44）。
2. **編譯與燒錄設定**：
   * 使用 VS Code 開啟 `esp32/` 資料夾（需安裝 **PlatformIO IDE** 擴充套件）。
   * 確認 `platformio.ini` 中已啟用 **OPI PSRAM** 支援，並包含 `NimBLE-Arduino` 與 `ArduinoJson` 函式庫。
   * 點擊 PlatformIO 工具列的 **Upload（上傳）** 將 `src/main.cpp` 燒錄至開發板（若需單獨測試序列埠透傳，可將 `src/tast.cpp.txt` 改名為 `.cpp` 並暫時排除 `main.cpp` 後編譯）。
3. **硬體啟動確認**：開啟 Serial Monitor（鮑率 `115200`），確認顯示 `PSRAM 狀態: 啟用`、`Grove Vision AI V2 AI就緒！` 與 `藍牙廣播已啟動，等待連線...`。

---

### 階段 3：啟動電腦端接收與本地 AI 網頁摘要系統

#### 1. 安裝 Python 執行環境
建議使用 Python 3.9 以上版本，安裝通訊、影像解碼與網頁摘要所需套件：
```bash
pip install bleak opencv-python numpy zxing-cpp requests beautifulsoup4 pillow
```

#### 2. 啟動本地端 Ollama AI 服務（用於網頁摘要）
1. 下載並安裝 [Ollama](https://ollama.com "Ollama official website") 服務（預設監聽 `http://localhost:11434`）。
2. 在終端機拉取並執行預設的語言模型（若要更換模型，請同步修改 `export_report.py` 頂部的 `OLLAMA_MODEL` 變數）：
   ```bash
   ollama run qwen2.5:1.5b
   ```

#### 3. 執行藍牙即時掃描接收
1. 開啟電腦藍牙功能，進入 `QRCode設備端測試/` 目錄並啟動接收程式：
   ```bash
   cd QRCode設備端測試
   python ble_qr_receiver.py
   ```
2. 程式會自動搜尋並連線至 `XIAO-ESP32-S3`。當鏡頭偵測到 QR Code 時，系統會即時接收裁剪圖片、進行雙引擎解碼，並自動建立 `qr_records.db` 與歸檔圖片至 `scanned_images/` 或 `failed_images/`。

#### 4. 開啟資料庫檢視器與生成 AI 概要
1. 保持在 `QRCode設備端測試/` 目錄下（確保與 `qr_records.db` 同層），開啟圖形化管理介面：
   ```bash
   python export_report.py
   ```
2. **介面核心操作**：
   * **篩選與堆疊**：頂部工具列支援關鍵字搜尋、狀態篩選（全部/成功/失敗），並可勾選「📂 同網址堆疊」折疊重複掃描的相同連結。
   * **生成 AI 摘要**：點選左側表格中任一筆包含網址（`http/https`）的紀錄，點擊右側面板的 **「✨ 抓取網頁並生成 AI 概要」**，系統將自動爬取網頁內文並透過本地 Ollama 產出 60~100 字繁體中文重點摘要。
   * **資料維護與匯出**：支援 `Ctrl+A` 全選與批量刪除（可選擇是否同步清理硬碟圖片）、點擊「🔢 重排 ID」整理連續編號，或點擊「📊 匯出 CSV」產生完整報表。
