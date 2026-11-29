# EcoVision 專案使用說明

EcoVision 是一個整合合成資料集生成與嵌入式裝置（XIAO-ESP32-S3）QR Code 辨識、歸檔及本地 AI 網頁摘要的視覺辨識系統。

## 專案目錄結構

```text
EcoVision/
├── 素材產生/               # COCO 格式 QR Code 訓練資料集生成工具
│   ├── run.py
│   ├── backgrounds/
│   └── qrcodes/
├── QRCode設備端測試/       # BLE 影像接收、解碼與本地 AI 資料庫檢視系統
│   ├── ble_receiver.py     # BLE 影像接收與解碼端
│   └── db_viewer.py        # Tkinter 資料庫檢視與 AI 摘要端
└── README.md
```

---

## 模組一：QRCode設備端測試（BLE 接收與 AI 資料庫檢視）

本模組透過 BLE 接收來自 `XIAO-ESP32-S3` 的影像進行多階段 QR Code 解碼、自動歸檔，並整合本地 **Ollama**（預設 `qwen2.5:1.5b`）產生網頁重點摘要。

* **環境安裝**：
  ```bash
  pip install opencv-python numpy bleak zxing-cpp requests beautifulsoup4 pillow
  ```
  並請確保本地 Ollama 服務運行於 `http://localhost:11434` 並已下載模型。
* **執行流程**：
  1. 啟動後端接收：`python ble_receiver.py`（透過 ACK 控制傳輸、支援 60 秒同網址合併歸檔）
  2. 啟動前端 GUI：`python db_viewer.py`（提供搜尋、批次管理、CSV 匯出與本地 AI 網頁摘要功能）

---

## 模組二：素材產生（COCO 資料集生成腳本）

`素材產生/run.py` 用於自動合成 COCO 格式的 QR Code 訓練資料集。

* **環境安裝**：
  ```bash
  pip install opencv-python numpy
  ```
* **目錄與執行方式**：
  需於 `backgrounds/` 與 `qrcodes/` 放入來源圖片後執行：
  ```bash
  cd 素材產生
  python run.py
  ```
  執行後會自動進行資料增強，並輸出包含 `annotations.json` 的 `dataset.zip`。

# `素材產生/run.py` 使用說明

## 1. 功能簡介  
`run.py` 是一個簡易的素材生成腳本，用於製作符合 COCO 資料集格式的 QR Code 影像。  
- 隨機選取背景與 QR Code 圖片  
- 進行尺寸調整、旋轉、亮度/對比度、模糊等資料增強  
- 產生對應的 COCO JSON 標註  
- 將所有圖片與 `annotations.json` 壓縮成 `dataset.zip`

## 2. 目錄結構  
```
素材產生/
├── run.py                # 主要程式碼
├── backgrounds/          # 背景圖片（jpg/png/jpeg）
├── qrcodes/              # QR Code 圖片（jpg/png/jpeg）
└── dataset.zip (生成後)   # COCO 資料集壓縮檔
```

> **注意**  
> - `backgrounds/` 與 `qrcodes/` 必須各自至少放入一張圖片；  
> - 圖片格式僅支援 `jpg`、`png`、`jpeg`。

## 3. 依賴與環境

| 套件 | 版本 | 安裝方式 |
|------|------|----------|
| Python | 3.7+ | 官方下載或使用 `pyenv` |
| `opencv-python` | 任意 | `pip install opencv-python` |
| `numpy` | 任意 | `pip install numpy` |

> **建議**：使用虛擬環境 (venv / conda) 以避免衝突。

## 4. 參數說明

| 參數 | 類型 | 作用 | 預設值 |
|------|------|------|--------|
| `BG_DIR` | string | 背景圖片來源資料夾 | `"backgrounds"` |
| `QR_DIR` | string | QR Code 圖片來源資料夾 | `"qrcodes"` |
| `OUTPUT_ZIP` | string | 最終輸出的 ZIP 檔名 | `"dataset.zip"` |
| `NUM_IMAGES_TO_GENERATE` | int | 想要生成的素材總數 | `1000` |
| `IMAGE_SIZE` | tuple | 背景圖片固定尺寸 | `(224, 224)` |

> 若需調整產生數量或圖片尺寸，直接修改對應變數即可。

## 5. 執行流程

```bash
# 1. 進入資料夾
cd 素材產生

# 2. 執行腳本
python run.py
```

- 執行後，腳本會在控制台顯示進度；  
- 生成完成後，`dataset.zip` 將會保留在同一資料夾。  
- `dataset.zip` 內包含：

  ```
  annotations.json   # COCO 標註檔
  images/
      QRCode-1.jpg
      QRCode-2.jpg
      ...
      QRCode-1000.jpg
  ```

## 6. 標註格式說明  
`annotations.json` 的結構符合 COCO 標準：

```json
{
  "images": [
    {
      "id": 1,
      "file_name": "QRCode-1.jpg",
      "width": 224,
      "height": 224,
      "original_id": "kL4sX8aB2... (35 char)"
    },
    ...
  ],
  "annotations": [
    {
      "id": 1,
      "image_id": 1,
      "category_id": 1,
      "bbox": [x_min, y_min, bbox_width, bbox_height],
      "area": bbox_width * bbox_height,
      "iscrowd": 0
    },
    ...
  ],
  "categories": [
    { "id": 1, "name": "QRCode" }
  ]
}
```

> - `bbox` 為 `[left, top, width, height]`，使用像素單位。  
> - 每張圖片僅包含一個 QR Code 標註。

## 7. 常見問題

| 問題 | 解決方案 |
|------|----------|
| 背景或 QR Code 圖片不載入 | 確認 `backgrounds/`、`qrcodes/` 中有合法格式圖片；檔名不宜包含特殊字元。 |
| 產生過程中出現 `cv2.error: (-215:Assertion failed)` | 圖片讀取失敗，檔案損毀或非圖片格式。重新檢查並替換。 |
| 生成數量過多導致記憶體不足 | 減少 `NUM_IMAGES_TO_GENERATE` 或使用較小的 `IMAGE_SIZE`。 |
| 產生的 `dataset.zip` 無法被其他 COCO 工具讀取 | 檢查 `annotations.json` 的 `bbox` 是否符合 `[x, y, width, height]`，且 `area` 正確。 |

## 8. 擴充功能建議

1. **多類別支持**  
   在 `categories` 中加入多個物件類別，並在迴圈中隨機選擇對應類別與圖片。

2. **多個 QR Code 混合**  
   在同一背景中貼多個 QR Code，並在 `annotations` 中逐一記錄。

3. **進階資料增強**  
   - 加入色彩抖動（HSV 隨機改變）  
   - 加入光暈、雜訊、遮罩等效果

4. **多平台部署**  
   將腳本打包成 CLI 工具，允許使用 `--num`、`--size` 等命令列參數。

---
# XIAO-ESP32-S3 BLE QR Code 掃描接收與 AI 資料庫檢視系統

本系統包含兩個核心模組：
1. **BLE 接收與解碼端（後端）**：透過藍牙低功耗（BLE）接收來自 `XIAO-ESP32-S3` 拍攝的影像，自動進行多階段 QR Code 解碼、圖片分類歸檔，並寫入本地 SQLite 資料庫。
2. **資料庫檢視與 AI 摘要端（前端 GUI）**：提供視覺化介面管理掃描紀錄、檢視原始圖片、批次匯出報表，並整合本地 **Ollama** 模型自動抓取網頁重點與生成摘要。

---

## 環境需求與安裝

### 1. Python 套件安裝
請確保已安裝 Python 3.8 以上版本，並執行以下指令安裝所需相依套件：

```bash
pip install opencv-python numpy bleak zxing-cpp requests beautifulsoup4 pillow
```
*(註：`tkinter` 與 `sqlite3` 為 Python 內建標準模組，通常無需額外安裝。)*

### 2. 本地 AI 服務設定（選用，供 AI 網頁摘要使用）
若需要使用「抓取網頁並生成 AI 概要」功能，請先安裝並啟動 [Ollama](https://ollama.com)：
1. 下載並安裝 Ollama 桌面版。
2. 開啟終端機下載預設模型（預設為 `qwen2.5:1.5b`）：
   ```bash
   ollama pull qwen2.5:1.5b
   ```
3. 確保 Ollama 服務在背景執行（預設埠號 `http://localhost:11434`）。

---

## 檔案與目錄結構說明

執行程式後，系統會自動在執行目錄下建立以下檔案與資料夾：

```text
專案目錄/
├── ble_receiver.py        # [模組一] BLE 影像接收與 QR 解碼主程式
├── db_viewer.py           # [模組二] Tkinter 資料庫檢視與 AI 摘要介面
├── qr_records.db          # SQLite 資料庫（自動建立，儲存所有掃描紀錄與 AI 摘要）
├── scanned_images/        # 成功解碼的圖片歸檔目錄（依時間與網址自動建立子資料夾）
└── failed_images/         # 解碼失敗或封包遺失的圖片保留目錄（便於除錯）
```

---

## 操作指南

### 第一步：啟動 BLE 影像接收器（後端）
1. 確認電腦的藍牙功能已開啟，且 `XIAO-ESP32-S3` 硬體設備已開機並處於廣播狀態。
2. 執行接收端程式：
   ```bash
   python ble_receiver.py
   ```
3. **運作機制**：
   * 程式會自動搜尋名稱為 `XIAO-ESP32-S3` 的裝置並進行連線。
   * 接收影像封包時會自動回傳 `ACK` 訊號控制流量，確保傳輸穩定。
   * 收到完整圖片後，系統會自動啟動雙引擎（`zxing-cpp` 與 `OpenCV`）進行多階段影像增強與解碼。
   * **自動歸檔**：若在 **60 秒內** 重複掃描相同網址，圖片會自動歸類至同一個資料夾；超過 60 秒或為新網址則會建立新資料夾。

---

### 第二步：啟動資料庫檢視器（前端 GUI）
在另一個終端機視窗執行檢視器程式（可與接收端同時運行）：

```bash
python db_viewer.py
```

#### 介面功能一覽

1. **頂部工具列**
   * **搜尋框**：輸入關鍵字可即時篩選「解碼網址」、「掃描時間」、「解碼階段」或「AI 概要」。
   * **狀態篩選**：可切換檢視 `全部`、`成功` 或 `失敗` 的紀錄。
   * **同網址堆疊**：預設開啟。將相同網址的多次掃描合併為群組，點擊左側的展開箭頭即可檢視該網址的所有歷史掃描時間與圖片。
   * **重新整理**：從資料庫重新載入最新掃描資料。
   * **重排 ID**：將現存紀錄的編號重新整理為 `1, 2, 3...` 連續編號（消除刪除資料後產生的空號）。
   * **批量刪除**：支援 `Ctrl+A` 全選或多選紀錄進行刪除，並可選擇是否同步刪除硬碟中的圖片檔。
   * **匯出 CSV**：將當前資料庫所有紀錄（含 AI 摘要）匯出為 UTF-8 BOM 編碼的 CSV 報表（Excel 開啟不亂碼）。

2. **右側檢視與 AI 控制面板**
   * **影像預覽**：點選左側表格任一列，即可預覽當時拍攝的原始照片。
   * **抓取網頁並生成 AI 概要**：當選取的紀錄為 `http://` 或 `https://` 開頭的網址時，點擊此按鈕會自動爬取網頁內文，並交由本地 Ollama 模型生成 60～100 字的繁體中文重點摘要，結果會自動存入資料庫。
   * **複製網址**：一鍵將解碼網址複製到系統剪貼簿。
   * **定位圖片**：直接開啟 Windows 檔案總管並選取該張圖片的實體檔案位置。

---

## 自訂參數調整

您可直接開啟程式碼修改頂部的常數設定以符合需求：

* **接收端設定**：
  * `DEVICE_NAME = "XIAO-ESP32-S3"`：修改目標藍牙裝置名稱。
  * `GROUP_TIMEOUT_SECONDS = 60`：修改同網址自動歸檔的時間閾值（單位：秒）。
* **檢視端設定**：
  * `OLLAMA_MODEL = "qwen2.5:1.5b"`：可依電腦硬體效能更換為其他本地模型（如 `llama3.2:1b`、`gemma2:2b`）。

---

## 常見問題排解

* **找不到資料庫 (`qr_records.db`)**：請確保 `db_viewer.py` 與 `ble_receiver.py` 位於同一個資料夾下，且已先執行過接收端程式以初始化資料庫。
* **AI 摘要顯示連線失敗**：請確認本地 Ollama 軟體是否已啟動，且終端機執行 `ollama list` 時有包含程式碼中設定的模型名稱。
* **網頁無法萃取正文**：部分網站具有防爬蟲機制、需要登入，或純粹依賴 JavaScript 動態渲染，系統會自動提示無法萃取。
