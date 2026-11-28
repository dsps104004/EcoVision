import asyncio
import os
import sys
import re
import sqlite3
import struct
import time
from datetime import datetime

import cv2
import numpy as np
from bleak import BleakClient, BleakScanner
import zxingcpp

# ==================== 參數設定 ====================
DEVICE_NAME = "XIAO-ESP32-S3"                      # 要搜尋的裝置名稱
CHAR_RX  = "6e400002-b5a3-f393-e0a9-e50e24dcca9e" # 接收 ACK / 指令的特徵值
CHAR_IMG = "6e400004-b5a3-f393-e0a9-e50e24dcca9e" # 接收圖片資料的特徵值

# 確定程式執行目錄（exe 或 .py）
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# 圖片、資料庫、歸檔相關路徑
BASE_SAVE_DIR = os.path.join(APP_DIR, "scanned_images")   # 成功掃描的圖片
FAILED_SAVE_DIR = os.path.join(APP_DIR, "failed_images")  # 失敗掃描的圖片
DB_PATH = os.path.join(APP_DIR, "qr_records.db")          # SQLite 資料庫

# 同一網址在 60 秒內歸檔到同一資料夾
GROUP_TIMEOUT_SECONDS = 60
# ==================================================

qr_detector = cv2.QRCodeDetector()
img_buffer = bytearray()   # 累積圖片資料
expected_size = 0          # 預期接收的整張圖片長度
packet_count = 0           # 接收封包計數
is_receiving = False       # 是否正在接收一張圖片
current_client = None      # 當前連線的 BLE client

# 追蹤最近一次成功掃描的狀態
last_scan_state = {
    "url": None,
    "timestamp": 0.0,
    "folder_path": None
}

def init_db():
    """建立必要資料夾與 SQLite 資料表"""
    os.makedirs(BASE_SAVE_DIR, exist_ok=True)
    os.makedirs(FAILED_SAVE_DIR, exist_ok=True)
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
        CREATE TABLE IF NOT EXISTS qr_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            scan_time TEXT NOT NULL,
            status TEXT NOT NULL,
            qr_content TEXT,
            image_path TEXT,
            decode_stage TEXT
        )
    ''')
    conn.commit()
    conn.close()
    print(f"🗄️ 資料庫與目錄已就緒 ({DB_PATH})")

def sanitize_folder_name(text: str) -> str:
    """將網址轉成合法的資料夾名稱（限制長度、移除非法字元）"""
    clean = re.sub(r'^https?://', '', text)
    clean = re.sub(r'[^\w\-]', '_', clean)
    clean = re.sub(r'_+', '_', clean).strip('_')
    return clean[:40] if clean else "unknown_qr"

def save_success_record(image_bytes: bytes, qr_content: str, stage: str):
    """存檔成功掃描的圖片，並寫入資料庫"""
    global last_scan_state
    now = time.time()
    now_dt = datetime.now()
    time_str_folder = now_dt.strftime("%Y%m%d_%H%M%S")
    time_str_db = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    # 判斷是否應該放到既有資料夾
    is_same_url = (qr_content == last_scan_state["url"])
    is_within_time = ((now - last_scan_state["timestamp"]) <= GROUP_TIMEOUT_SECONDS)

    if is_same_url and is_within_time and last_scan_state["folder_path"]:
        target_folder = last_scan_state["folder_path"]
        print(f"📂 短時間重複網址，歸檔至現有資料夾: {target_folder}")
    else:
        safe_name = sanitize_folder_name(qr_content)
        folder_name = f"{time_str_folder}_{safe_name}"
        target_folder = os.path.join(BASE_SAVE_DIR, folder_name)
        os.makedirs(target_folder, exist_ok=True)
        print(f"📁 建立新歸檔資料夾: {target_folder}")

    # 更新最近掃描狀態
    last_scan_state["url"] = qr_content
    last_scan_state["timestamp"] = now
    last_scan_state["folder_path"] = target_folder

    # 儲存圖片檔
    img_filename = f"img_{now_dt.strftime('%H%M%S_%f')[:-3]}.jpg"
    img_full_path = os.path.join(target_folder, img_filename)
    with open(img_full_path, "wb") as f:
        f.write(image_bytes)

    # 寫入資料庫
    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
        INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage)
        VALUES (?, 'SUCCESS', ?, ?, ?)
    ''', (time_str_db, qr_content, img_full_path, stage))
    conn.commit()
    conn.close()
    print(f"💾 [成功] 已存入資料庫與硬碟 -> {img_full_path}")

def save_failed_record(image_bytes: bytes, reason: str):
    """存檔失敗掃描的圖片，並寫入資料庫"""
    now_dt = datetime.now()
    time_str_db = now_dt.strftime("%Y-%m-%d %H:%M:%S")
    img_full_path = ""

    if image_bytes:
        img_filename = f"fail_{now_dt.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{reason}.jpg"
        img_full_path = os.path.join(FAILED_SAVE_DIR, img_filename)
        with open(img_full_path, "wb") as f:
            f.write(image_bytes)
        print(f"⚠️ [失敗存檔] 圖片已保留至 -> {img_full_path}")

    conn = sqlite3.connect(DB_PATH)
    cur = conn.cursor()
    cur.execute('''
        INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage)
        VALUES (?, 'FAILED', '', ?, ?)
    ''', (time_str_db, img_full_path, reason))
    conn.commit()
    conn.close()

async def send_ack():
    """回傳 ACK，告知 ESP32 可繼續傳送下一批封包"""
    if current_client and current_client.is_connected:
        try:
            await current_client.write_gatt_char(CHAR_RX, b"ACK", response=False)
        except Exception:
            pass

def try_all_decoders(gray_img):
    """雙引擎解碼：先 zxing‑cpp，再 OpenCV"""
    results = zxingcpp.read_barcodes(gray_img)
    if results:
        return results[0].text
    data, _, _ = qr_detector.detectAndDecode(gray_img)
    return data if data else None

def process_and_decode(image_bytes: bytes):
    """針對低解析度、低對比影像的四階段解碼流程"""
    if not image_bytes:
        save_failed_record(b"", "PACKET_LOSS")
        return False

    nparr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode