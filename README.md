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

*(階段 1 與階段 2 維持不變，階段 3 更新如下)*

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
