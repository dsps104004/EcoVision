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
