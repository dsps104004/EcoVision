# 視界微聽 EcoVision — 軟體與韌體程式架構說明

本系統旨在透過穿戴式硬體解決傳統手機掃描 QR Code 步驟繁瑣的痛點，並協助視障者及弱勢族群無障礙獲取實體環境資訊。整體程式架構橫跨**模型訓練資料生成**、**邊緣端韌體控制（ESP32-S3）**，以及**接收端解碼與本地 AI 摘要系統（Python）**三大模組。

---

## 系統整體資料流架構

```text
[模型訓練階段] Python 合成資料集 ──▶ 訓練 Grove Vision AI V2 偵測模型
                                              │
[邊緣端運作]   Grove Vision AI V2 (偵測座標與擷取畫面)
                      │ (921600 bps 高速 UART)
               XIAO ESP32-S3 (Base64解碼 ➔ ROI智慧裁剪 ➔ 灰階JPEG壓縮)
                      │ (BLE 低功耗藍牙分包與 ACK 流控)
[接收端處理]   Python 藍牙接收端 (雙引擎解碼 zxing-cpp / OpenCV ➔ 寫入 SQLite)
                      │
               Python GUI 檢視器 (網頁爬蟲 ➔ 本地 Ollama AI 摘要 ➔ 報表匯出)
```

---

## 一、 模型訓練與前處理模組

### 1. 自動化訓練素材與標註生成腳本
* **功能定位**：由於市面缺乏適用於 Grove Vision AI Module V2 的現成 QR Code 偵測模型，此腳本用於在本地端自動合成大量多樣化的訓練樣本。
* **核心技術與實作細節**：
  * **影像合成與變形（OpenCV / NumPy）**：讀取背景圖庫與 QR Code 樣本，強制統一底圖為 `224x224` 規格，並對 QR Code 進行隨機縮放（佔畫面 15%~40%）、隨機旋轉（-30° 至 +30°）以及隨機位置貼合。
  * **環境干擾模擬**：隨機調整合成影像的亮度（`alpha: 0.7~1.3`）、對比度（`beta: -30~30`）並加入高斯模糊（`3x3` 或 `5x5` 核心），模擬真實穿戴環境中的晃動與光線變化。
  * **COCO 格式自動標註**：程式在貼合的同時自動計算邊界框（Bounding Box）座標與面積，生成標準 `annotations.json` 並與圖片一併打包為 `dataset.zip`，可直接匯入官方平台進行模型訓練。

---

## 二、 邊緣端韌體模組（XIAO ESP32-S3）

### 2. 雙核影像裁剪與 BLE 傳輸主程式（C++ / Arduino）
* **功能定位**：作為系統的運算與通訊中樞，負責向視覺模組發送推論指令、解析回傳的 JSON 與影像，並透過低功耗藍牙（BLE）將裁剪後的局部圖片傳送至接收端。
* **核心技術與實作細節**：
  * **PSRAM 記憶體管理與雙核架構**：利用 ESP32-S3 內建的 8MB PSRAM 分配大容量的序列埠接收緩衝區（`PARSE_BUF_SIZE`）與影像畫布，並透過 FreeRTOS 建立獨立背景任務（`ImageProcessorTask`）搭配二進位訊號量（Semaphore），確保序列埠接收與影像解碼互不阻塞。
  * **ROI 智慧裁剪與位元組對齊（TJPGD）**：解析視覺模組回傳的 `boxes` 座標後，向外擴展 `30px` 安全邊距（Padding），並將寬高強制對齊為 **4 的倍數**、起始座標對齊偶數，藉此避免硬體 JPEG 編碼時發生跨距錯位（Stride Mismatch）。透過 `tjpgd` 進行局部區域解碼並轉為單通道灰階，大幅縮小傳輸資料量。
  * **BLE 雙通道與滑動視窗流控（ACK 機制）**：建立名為 `XIAO-ESP32-S3` 的 BLE 服務，將裁剪後的 JPEG 依 `240 Bytes` 切片發送，並加上 `0xAA 0xBB` 檔頭與 `0xCC 0xDD` 檔尾。每傳送 4 個封包便等待接收端回傳 `"ACK"` 確認訊號（附帶 300ms 逾時防死鎖機制），確保無線傳輸不掉包。

### 3. 硬體序列埠高速橋接測試程式（C++ / Arduino）
* **功能定位**：開發與除錯階段使用的 UART 透傳工具。
* **核心技術與實作細節**：將電腦端 USB 序列埠與 Grove Vision AI V2 的硬體序列埠（腳位 TX 43 / RX 44）皆設定為 `921600 bps` 高波特率並配置 32KB 緩衝區，用於直接測試 `AT` 指令集與觀察鏡頭原始回傳封包。

---

## 三、 接收端解碼與應用模組（Python）

### 4. BLE 影像接收與雙引擎解碼服務
* **功能定位**：負責與 ESP32-S3 建立藍牙連線、重組圖片封包、執行高容錯率 QR Code 解碼，並將掃描紀錄結構化儲存。
* **核心技術與實作細節**：
  * **非同步封包重組（Bleak）**：透過 `asyncio` 與 `bleak` 監聽 `CHAR_IMG` 特徵值，依據檔頭長度資訊累積封包，並在適當時機透過 `CHAR_RX` 回傳 `ACK` 訊號控制流量。
  * **雙引擎四階段解碼流程**：針對穿戴裝置在移動中產生的低解析度、低對比影像，優先採用辨識率極高的 **`zxing-cpp`** 引擎，若失敗則自動切換至 **OpenCV (`QRCodeDetector`)** 進行多階段影像增強後重試。
  * **智慧歸檔與 SQLite 紀錄**：所有掃描結果（含成功與失敗原因、觸發解碼階段）皆寫入 `qr_records.db`。若在 60 秒內重複掃描相同網址，系統會自動將圖片歸檔至同一個時間戳記資料夾，避免檔案雜亂。

### 5. 資料庫檢視器與本地 AI 網頁摘要系統（Tkinter + Ollama）
* **功能定位**：提供視覺化的歷史紀錄管理介面，並結合大型語言模型（LLM）將掃描到的網頁連結轉化為精簡重點，落實「實體世界資訊過濾網」的核心理念。
* **核心技術與實作細節**：
  * **資料管理與同網址堆疊（Tkinter Treeview）**：支援即時關鍵字搜尋、狀態篩選（全部/成功/失敗）、欄位排序、ID 重新連續編號，並提供「同網址堆疊」模式，可將重複掃描的相同連結折疊收納。
  * **非同步網頁爬蟲與本地 LLM 摘要**：當選取包含網址的紀錄時，程式會啟動背景執行緒（`threading`），利用 `requests` 與 `BeautifulSoup` 萃取網頁標題與正文（過濾導覽列與腳本雜訊），接著呼叫本地端 **Ollama API**（預設使用 `qwen2.5:1.5b` 模型），生成 60 至 100 字以內的繁體中文精簡結論並回寫至資料庫。
  * **一鍵匯出報表**：支援將包含掃描時間、解碼階段、圖片路徑與 AI 網頁概要的完整紀錄匯出為 UTF-8 編碼的 CSV 報表。
---

## 四、 專案檔案結構說明

為方便開發、部署與維護，建議將專案檔案依運作平台劃分為以下目錄結構：

```text
EcoVision-Project/
├── 1_Dataset_Generator/             # 【訓練素材生成端】
│   ├── backgrounds/                 # (需自備) 存放各類真實場景背景圖片 (.jpg/.png)
│   ├── qrcodes/                     # (需自備) 存放原始 QR Code 圖片 (.jpg/.png)
│   ├── generate_coco_dataset.py     # 自動化合成影像與生成 COCO 標註腳本
│   └── dataset.zip                  # 執行後自動輸出的標準訓練壓縮包
│
├── 2_Firmware_ESP32S3/              # 【邊緣硬體韌體端】
│   ├── main_ble_cropper/            # 主程式：雙核影像裁剪與 BLE 傳輸韌體 (.ino/.cpp)
│   └── uart_bridge_test/            # 除錯工具：921600 bps 硬體序列埠透傳測試程式 (.ino/.cpp)
│
└── 3_Receiver_Client/               # 【電腦/手機接收與管理端】
    ├── ble_qr_receiver.py           # 藍牙 BLE 影像接收、雙引擎解碼與資料庫寫入主程式
    ├── db_viewer_ai_summary.py      # Tkinter 圖形化資料庫檢視器與本地 AI 網頁摘要工具
    ├── qr_records.db                # (自動生成) SQLite 掃描歷史紀錄資料庫
    ├── scanned_images/              # (自動生成) 成功解碼的圖片（依時間與網址自動分資料夾歸檔）
    ├── failed_images/               # (自動生成) 解碼失敗或掉包的圖片（附帶失敗原因標籤）
    └── qr_report_YYYYMMDD_HHMMSS.csv # (手動匯出) 包含 AI 網頁概要的 CSV 統計報表
```

---

## 五、 環境建置與操作使用說明

### 階段 1：生成訓練素材並訓練 AI 模型（選用）
若需重新訓練或擴充 Grove Vision AI Module V2 的 QR Code 偵測模型，請執行以下步驟：
1. **準備素材**：在 `1_Dataset_Generator/` 目錄下建立 `backgrounds` 與 `qrcodes` 兩個資料夾，分別放入背景圖與 QR Code 圖片。
2. **安裝依賴套件**：
   ```bash
   pip install opencv-python numpy
   ```
3. **執行生成腳本**：
   ```bash
   python generate_coco_dataset.py
   ```
4. **匯入訓練**：腳本完成後會自動清理暫存檔並產出 `dataset.zip`（內含 `images/` 與 `annotations.json`），可直接上傳至 Seeed SenseCraft AI 平台進行模型訓練與部署。

---

### 階段 2：硬體連線與 ESP32-S3 韌體燒錄
1. **硬體組裝**：將 **Grove Vision AI Module V2** 透過雙排 7-Pin 排針直接疊加插接於 **Seeed Studio XIAO ESP32-S3** 背部（確認 TX 腳位為 43、RX 腳位為 44）。
2. **開發環境設定（Arduino IDE）**：
   * 開發板選擇：`XIAO_ESP32S3`
   * **重要設定**：務必開啟 **`PSRAM: "OPI PSRAM"`**（程式依賴 8MB PSRAM 進行大緩衝區與影像裁剪運算）。
   * 安裝必要函式庫：`NimBLE-Arduino`、`ArduinoJson`（v7 以上）。
3. **燒錄與驗證**：
   * 將主程式燒錄至 XIAO ESP32-S3，開啟序列埠監控視窗（鮑率 `115200`）。
   * 確認畫面顯示 `PSRAM 狀態: 啟用`、`Grove Vision AI V2 AI就緒！` 以及 `藍牙廣播已啟動，等待連線...` 即代表硬體端啟動成功。

---

### 階段 3：啟動接收端與本地 AI 網頁摘要系統

#### 1. 安裝 Python 執行環境
建議使用 Python 3.9 以上版本，並安裝以下通訊、影像解碼與爬蟲套件：
```bash
pip install bleak opencv-python numpy zxing-cpp requests beautifulsoup4 pillow
```

#### 2. 啟動本地端 Ollama AI 服務（用於網頁摘要）
1. 下載並安裝 [Ollama](https://ollama.com "Ollama official website")。
2. 開啟終端機下載預設的輕量級語言模型（若需更換模型，請同步修改 `db_viewer_ai_summary.py` 中的 `OLLAMA_MODEL` 變數）：
   ```bash
   ollama run qwen2.5:1.5b
   ```
3. 確認 Ollama 在背景運行（預設監聽 `http://localhost:11434`）。

#### 3. 執行藍牙即時掃描接收
1. 開啟電腦藍牙功能，執行接收端程式：
   ```bash
   python ble_qr_receiver.py
   ```
2. 程式會自動搜尋並連線至 `XIAO-ESP32-S3`。當鏡頭偵測到 QR Code 時，終端機將即時顯示裁剪尺寸、解碼階段與儲存路徑，並自動建立 `qr_records.db` 與圖片歸檔資料夾。

#### 4. 開啟資料庫檢視器與生成 AI 概要
1. 另開終端機執行圖形化管理介面（需與 `qr_records.db` 位於同一目錄）：
   ```bash
   python db_viewer_ai_summary.py
   ```
2. **操作功能說明**：
   * **篩選與堆疊**：頂部工具列可依關鍵字搜尋、篩選「成功/失敗」狀態，並勾選「📂 同網址堆疊」折疊重複掃描的相同連結。
   * **生成 AI 摘要**：點選左側表格中任一筆包含網址（`http/https`）的紀錄，點擊右側面板的 **「✨ 抓取網頁並生成 AI 概要」**，系統將自動爬取網頁內文並透過本地 Ollama 產出 60~100 字繁體中文重點摘要。
   * **資料維護與匯出**：支援 `Ctrl+A` 全選與批量刪除（可選擇是否同步刪除硬碟圖片）、點擊「🔢 重排 ID」消除刪除後的空號，或點擊「📊 匯出 CSV」產生完整報表。
