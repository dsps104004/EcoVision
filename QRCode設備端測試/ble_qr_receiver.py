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

# ==================== 參數配置 ====================
DEVICE_NAME = "XIAO-ESP32-S3" 
CHAR_RX  = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
CHAR_IMG = "6e400004-b5a3-f393-e0a9-e50e24dcca9e"

# 鎖定執行檔 (.exe) 或腳本 (.py) 所在的真實資料夾
if getattr(sys, 'frozen', False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

# 儲存與歸檔設定
BASE_SAVE_DIR = os.path.join(APP_DIR, "scanned_images")   # 成功圖片總目錄
FAILED_SAVE_DIR = os.path.join(APP_DIR, "failed_images")  # 失敗圖片獨立目錄
DB_PATH = os.path.join(APP_DIR, "qr_records.db")          # SQLite 資料庫路徑
GROUP_TIMEOUT_SECONDS = 60            # 短時間定義（秒）：60秒內同網址存同資料夾
# ==================================================

qr_detector = cv2.QRCodeDetector()
img_buffer = bytearray()
expected_size = 0
packet_count = 0
is_receiving = False
current_client = None  

# 追蹤最近一次成功掃描狀態
last_scan_state = {
    "url": None,
    "timestamp": 0.0,
    "folder_path": None
}

def init_db():
    """初始化 SQLite 資料庫與資料夾"""
    os.makedirs(BASE_SAVE_DIR, exist_ok=True)
    os.makedirs(FAILED_SAVE_DIR, exist_ok=True)
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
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
    """將網址轉換為合法的資料夾名稱"""
    clean = re.sub(r'^https?://', '', text)
    clean = re.sub(r'[^\w\-]', '_', clean)
    clean = re.sub(r'_+', '_', clean).strip('_')
    return clean[:40] if clean else "unknown_qr"

def save_success_record(image_bytes: bytes, qr_content: str, stage: str):
    """儲存成功解碼的圖片（短時間同網址同資料夾）並寫入資料庫"""
    global last_scan_state
    now = time.time()
    now_dt = datetime.now()
    time_str_folder = now_dt.strftime("%Y%m%d_%H%M%S")
    time_str_db = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    is_same_url = (qr_content == last_scan_state["url"])
    is_within_time = ((now - last_scan_state["timestamp"]) <= GROUP_TIMEOUT_SECONDS)

    if is_same_url and is_within_time and last_scan_state["folder_path"]:
        target_folder = last_scan_state["folder_path"]
        print(f"📂 偵測到短時間重複網址，歸檔至現有資料夾: {target_folder}")
    else:
        safe_name = sanitize_folder_name(qr_content)
        folder_name = f"{time_str_folder}_{safe_name}"
        target_folder = os.path.join(BASE_SAVE_DIR, folder_name)
        os.makedirs(target_folder, exist_ok=True)
        print(f"📁 建立新歸檔資料夾: {target_folder}")

    last_scan_state["url"] = qr_content
    last_scan_state["timestamp"] = now
    last_scan_state["folder_path"] = target_folder

    img_filename = f"img_{now_dt.strftime('%H%M%S_%f')[:-3]}.jpg"
    img_full_path = os.path.join(target_folder, img_filename)
    
    with open(img_full_path, "wb") as f:
        f.write(image_bytes)

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage)
        VALUES (?, 'SUCCESS', ?, ?, ?)
    ''', (time_str_db, qr_content, img_full_path, stage))
    conn.commit()
    conn.close()
    print(f"💾 [成功] 已存入資料庫與硬碟 -> {img_full_path}")

def save_failed_record(image_bytes: bytes, reason: str):
    """儲存解碼失敗的圖片至獨立資料夾，並將失敗原因寫入資料庫"""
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
    cursor = conn.cursor()
    cursor.execute('''
        INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage)
        VALUES (?, 'FAILED', '', ?, ?)
    ''', (time_str_db, img_full_path, reason))
    conn.commit()
    conn.close()

async def send_ack():
    """快速回傳 ACK 讓 ESP32 繼續發送下一批封包"""
    if current_client and current_client.is_connected:
        try:
            await current_client.write_gatt_char(CHAR_RX, b"ACK", response=False)
        except Exception:
            pass

import cv2
import numpy as np
import zxingcpp

qr_detector = cv2.QRCodeDetector()

def try_all_decoders(gray_img):
    """雙引擎解碼：優先使用容錯率極高的 zxing-cpp，再輔以 OpenCV"""
    results = zxingcpp.read_barcodes(gray_img)
    if results:
        return results[0].text
    
    data, _, _ = qr_detector.detectAndDecode(gray_img)
    if data:
        return data
    return None

def process_and_decode(image_bytes: bytes):
    """針對低解析度、低對比糊化影像優化的 4 階段解碼管線"""
    if not image_bytes:
        save_failed_record(b"", "PACKET_LOSS")
        return False

    nparr = np.frombuffer(image_bytes, np.uint8)
    img = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
    if img is None:
        save_failed_record(image_bytes, "圖片接收失敗")

        return False

    # 第 1 關：原圖雙引擎直解
    res = try_all_decoders(img)
    if res:
        print(f"\n🎉【成功解碼 (原圖)】內容：{res}")
        save_success_record(image_bytes, res, "原圖")
        return True

    # 第 2 關：3倍 Lanczos4 放大 + 強效銳化（專治低解析度糊化）
    enlarged = cv2.resize(img, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
    gaussian_blur = cv2.GaussianBlur(enlarged, (0, 0), 2.0)
    unsharp = cv2.addWeighted(enlarged, 2.0, gaussian_blur, -1.0, 0)
    res = try_all_decoders(unsharp)
    if res:
        print(f"\n🎉【成功解碼 (3倍放大+銳化)】內容：{res}")
        save_success_record(image_bytes, res, "3倍放大+銳化")
        return True

    # 第 3 關：大津法全域自動二值化（專治畫面整體灰暗、缺乏純黑純白）
    _, otsu_thresh = cv2.threshold(unsharp, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    res = try_all_decoders(otsu_thresh)
    if res:
        print(f"\n🎉【成功解碼 (Otsu二值化)】內容：{res}")
        save_success_record(image_bytes, res, "Otsu二值化")
        return True

    # 第 4 關：自適應局部二值化（應對光影不均）
    adaptive_thresh = cv2.adaptiveThreshold(
        unsharp, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 5
    )
    res = try_all_decoders(adaptive_thresh)
    if res:
        print(f"\n🎉【成功解碼 (自適應二值化)】內容：{res}")
        save_success_record(image_bytes, res, "自適應二值化")
        return True

    print("\n🔍 圖片完整，但 4 階段增強後仍未偵測到有效 QR Code")
    save_failed_record(image_bytes, "未偵測到有效 QR Code")
    return False

async def handle_complete_image(image_bytes: bytes):
    """非同步處理圖片解碼與回傳指令"""
    success = await asyncio.to_thread(process_and_decode, image_bytes)
    
    if current_client and current_client.is_connected:
        command = "CMD+QR:OK\r\n" if success else "CMD+QR:FAIL\r\n"
        try:
            await current_client.write_gatt_char(CHAR_RX, command.encode('utf-8'), response=False)
            print(f"📤 已回傳指令 -> {command.strip()}")
        except Exception as e:
            print(f"💥 回傳指令失敗: {e}")

def notification_handler(sender, data: bytearray):
    """監聽 CHAR_IMG 傳來的圖片數據並執行批次 ACK"""
    global img_buffer, expected_size, packet_count, is_receiving
    
    # 1. 檢查標頭 [0xAA, 0xBB]（已修正索引 [0] 與）
    if len(data) == 6 and data[0] == 0xAA and data[1] == 0xBB:
        expected_size = struct.unpack('>I', data[2:6])[0]
        img_buffer.clear()
        packet_count = 0
        is_receiving = True
        print(f"\n📦 收到 Header！預期大小: {expected_size} bytes")
        return

    # 2. 檢查結尾 [0xCC, 0xDD]（已修正索引 [0] 與）
    if len(data) == 2 and data[0] == 0xCC and data[1] == 0xDD:
        if is_receiving:
            received_len = len(img_buffer)
            print(f"\n✅ 收到 Tail！實際接收: {received_len} / {expected_size} bytes")
            is_receiving = False
            
            if received_len == expected_size:
                complete_data = bytes(img_buffer)
                asyncio.create_task(handle_complete_image(complete_data))
            else:
                print(f"❌ 漏包警告：預期 {expected_size} bytes，但只收到 {received_len} bytes")
                asyncio.create_task(handle_complete_image(b""))
            
            img_buffer.clear()
        return

    # 3. 接收圖片碎片並觸發 ACK
    if is_receiving:
        img_buffer.extend(data)
        packet_count += 1
        print(f"⏳ 接收中: {len(img_buffer)} / {expected_size} bytes", end="\r")
        
        if packet_count % 4 == 0 or len(img_buffer) >= expected_size:
            asyncio.create_task(send_ack())

async def main():
    global current_client
    init_db()
    
    print(f"🔍 正在搜尋 '{DEVICE_NAME}'...")
    device = await BleakScanner.find_device_by_filter(lambda d, adv: adv.local_name == DEVICE_NAME)
    
    if not device:
        print("❌ 找不到裝置。")
        return

    print(f"🔗 正在連線至 [{device.address}]...")
    async with BleakClient(device) as client:
        current_client = client
        if client.is_connected:
            print(f"💖 連線成功！目前協商的 MTU 大小為: {client.mtu_size} bytes")
            await client.start_notify(CHAR_IMG, notification_handler)
            print("📡 開始監聽圖片數據...")
            
            while client.is_connected:
                await asyncio.sleep(1)
            print("\n🔌 藍牙連線已斷開。")

if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        print("\n🛑 程式結束。")
