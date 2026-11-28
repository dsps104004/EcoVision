import cv2
import numpy as np
import os
import random
import json
import string
import zipfile

# ==================== 設定區 ====================
BG_DIR = "backgrounds"          # 背景圖片來源資料夾
QR_DIR = "qrcodes"              # QR Code 圖片來源資料夾
OUTPUT_ZIP = "dataset.zip"      # 最終輸出的標準 ZIP 壓縮檔檔名
NUM_IMAGES_TO_GENERATE = 1000   # 想要生成的素材總數
IMAGE_SIZE = (224, 224)         # 依範本規格固定底圖尺寸為 224x224

# 暫存目錄（包裝成 zip 後會自動清理）
TEMP_DIR = "coco_temp"
IMAGES_OUT_DIR = os.path.join(TEMP_DIR, "images")
os.makedirs(IMAGES_OUT_DIR, exist_ok=True)

# 讀取素材檔案清單
bg_files = [os.path.join(BG_DIR, f) for f in os.listdir(BG_DIR) if f.endswith(('.jpg', '.png', '.jpeg'))]
qr_files = [os.path.join(QR_DIR, f) for f in os.listdir(QR_DIR) if f.endswith(('.jpg', '.png', '.jpeg'))]

# 隨機產生 original_id 用的函式
def generate_original_id(length=35):
    letters_and_digits = string.ascii_letters + string.digits
    return ''.join(random.choice(letters_and_digits) for _ in range(length))

# 初始化標準 COCO JSON 結構
coco_output = {
    "images": [],
    "annotations": [],
    "categories": [
        {
            "id": 1,
            "name": "QRCode"
        }
    ]
}

print(f"開始生成 {NUM_IMAGES_TO_GENERATE} 張圖片並計算 COCO 標註...")

for i in range(NUM_IMAGES_TO_GENERATE):
    image_id = i + 1  # 圖片 ID 從 1 開始
    file_name = f"QRCode-{image_id}.jpg"
    
    # 1. 隨機挑選背景與 QR Code
    bg_path = random.choice(bg_files)
    qr_path = random.choice(qr_files)
    
    bg = cv2.imread(bg_path)
    qr = cv2.imread(qr_path)
    
    # 2. 強制縮放背景為 224x224 標準規格
    bg = cv2.resize(bg, IMAGE_SIZE)
    bg_h, bg_w, _ = bg.shape
    
    # 3. 隨機縮放 QR Code（模擬遠近，佔畫面的 15% 到 40%）
    scale = random.uniform(0.15, 0.40)
    qr_size = int(max(bg_h, bg_w) * scale)
    qr = cv2.resize(qr, (qr_size, qr_size))
    
    # 4. 數據增強：隨機旋轉 QR Code
    angle = random.uniform(-30, 30)
    M = cv2.getRotationMatrix2D((qr_size/2, qr_size/2), angle, 1.0)
    qr = cv2.warpAffine(qr, M, (qr_size, qr_size), borderValue=(255, 255, 255))
    
    # 5. 隨機挑選貼上位置
    x_min = random.randint(0, bg_w - qr_size)
    y_min = random.randint(0, bg_h - qr_size)
    x_max = x_min + qr_size
    y_max = y_min + qr_size
    
    # 將 QR Code 覆蓋至背景
    bg[y_min:y_max, x_min:x_max] = qr
    
    # 6. 模擬環境：隨機亮度與對比度調整
    alpha = random.uniform(0.7, 1.3)
    beta = random.randint(-30, 30)
    bg = cv2.convertScaleAbs(bg, alpha=alpha, beta=beta)
    
    # 隨機模糊
    if random.random() > 0.4:
        k_size = random.choice([3, 5])
        bg = cv2.GaussianBlur(bg, (k_size, k_size), 0)
        
    # 7. 儲存圖片至暫存夾
    cv2.imwrite(os.path.join(IMAGES_OUT_DIR, file_name), bg)
    
    # 8. 紀錄影像結構資訊 (images)
    orig_id = generate_original_id()
    image_info = {
        "id": image_id,
        "file_name": file_name,
        "width": bg_w,
        "height": bg_h,
        "original_id": orig_id
    }
    coco_output["images"].append(image_info)
    
    # 9. 紀錄標註資訊 (annotations)
    bbox_w = x_max - x_min
    bbox_h = y_max - y_min
    area = bbox_w * bbox_h
    
    anno_info = {
        "id": image_id,           # 標註 ID 與圖片一致
        "image_id": image_id,
        "category_id": 1,
        "bbox": [x_min, y_min, bbox_w, bbox_h],
        "area": area,
        "iscrowd": 0
    }
    coco_output["annotations"].append(anno_info)

# 10. 將 COCO 標註寫入暫存根目錄下的 annotations.json
json_file_path = os.path.join(TEMP_DIR, "annotations.json")
with open(json_file_path, "w", encoding="utf-8") as f:
    json.dump(coco_output, f, indent=2, ensure_ascii=False)

print("圖片與標註檔生成完畢，開始封裝至標準 ZIP 壓縮檔...")

# 11. 自動封裝成標準 ZIP 檔案結構
with zipfile.ZipFile(OUTPUT_ZIP, 'w', zipfile.ZIP_DEFLATED) as zipf:
    # 首先把 annotations.json 放到 zip 的根目錄下
    zipf.write(json_file_path, "annotations.json")
    
    # 接著把 images 資料夾裡面的圖片依序寫入 zip
    for root, dirs, files in os.walk(IMAGES_OUT_DIR):
        for file in files:
            full_path = os.path.join(root, file)
            # 在 zip 內的相對路徑為 images/QRCode-X.jpg
            archive_name = os.path.join("images", file)
            zipf.write(full_path, archive_name)

print("正在清理暫存檔案...")
# 12. 清理暫存目錄與檔案
for file in os.listdir(IMAGES_OUT_DIR):
    os.remove(os.path.join(IMAGES_OUT_DIR, file))
os.rmdir(IMAGES_OUT_DIR)
os.remove(json_file_path)
os.rmdir(TEMP_DIR)

print(f"【成功】已完美導出標準 COCO 資料集壓縮檔：'{OUTPUT_ZIP}'！")
