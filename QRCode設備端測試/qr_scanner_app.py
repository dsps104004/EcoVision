import asyncio
import ctypes
import csv
import os
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime
import tkinter as tk
from tkinter import messagebox, ttk

import cv2
import edge_tts
import numpy as np
import zxingcpp
from bleak import BleakClient, BleakScanner
from google import genai
from google.genai import types
from PIL import Image, ImageTk

# ==================== 參數配置 ====================
DEVICE_NAME = "XIAO-ESP32-S3"
CHAR_RX  = "6e400002-b5a3-f393-e0a9-e50e24dcca9e"
CHAR_IMG = "6e400004-b5a3-f393-e0a9-e50e24dcca9e"

# 鎖定執行檔 (.exe) 或腳本 (.py) 所在的真實資料夾
if getattr(sys, "frozen", False):
    APP_DIR = os.path.dirname(sys.executable)
else:
    APP_DIR = os.path.dirname(os.path.abspath(__file__))

BASE_SAVE_DIR = os.path.join(APP_DIR, "scanned_images")   # 成功圖片總目錄
FAILED_SAVE_DIR = os.path.join(APP_DIR, "failed_images")  # 失敗圖片獨立目錄
DB_PATH = os.path.join(APP_DIR, "qr_records.db")          # SQLite 資料庫路徑
ENV_PATH = os.path.join(APP_DIR, ".env")                  # API 金鑰設定檔
GROUP_TIMEOUT_SECONDS = 60                                # 60秒內同內容存同資料夾

def load_api_key_from_env(env_path: str) -> str:
    """從同目錄的 .env 檔案讀取 GEMINI_API_KEY"""
    if os.path.exists(env_path):
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    if key.strip() == "GEMINI_API_KEY":
                        return val.strip().strip('"').strip("'")
    return os.environ.get("GEMINI_API_KEY", "")

GEMINI_API_KEY = load_api_key_from_env(ENV_PATH)
GEMINI_MODEL = "gemini-3.5-flash-lite"
TTS_VOICE = "zh-TW-HsiaoChenNeural"  # 台灣女聲：zh-TW-HsiaoChenNeural / 台灣男聲：zh-TW-YunJheNeural
# ==================================================


class QRDecoderEngine:
    """負責資料庫讀寫、圖片歸檔與 4 階段 QR Code 影像解碼"""

    def __init__(self):
        self.qr_detector = cv2.QRCodeDetector()
        self.last_scan_state = {
            "url": None,
            "timestamp": 0.0,
            "folder_path": None
        }
        self.init_db()

    def init_db(self):
        """初始化資料夾與統一結構的 SQLite 資料庫"""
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
                decode_stage TEXT,
                ai_summary TEXT DEFAULT ''
            )
        ''')
        # 相容舊版資料庫：若缺少 ai_summary 欄位則自動補上
        cursor.execute("PRAGMA table_info(qr_logs)")
        columns = [row[1] for row in cursor.fetchall()]
        if "ai_summary" not in columns:
            cursor.execute("ALTER TABLE qr_logs ADD COLUMN ai_summary TEXT DEFAULT ''")
        conn.commit()
        conn.close()

    @staticmethod
    def sanitize_folder_name(text: str) -> str:
        """將內容轉換為合法的資料夾名稱"""
        clean = re.sub(r'^https?://', '', text)
        clean = re.sub(r'[^\w\-]', '_', clean)
        clean = re.sub(r'_+', '_', clean).strip('_')
        return clean[:40] if clean else "unknown_qr"

    def save_success_record(self, image_bytes: bytes, qr_content: str, stage: str):
        """儲存成功解碼的圖片（短時間同內容同資料夾）並寫入資料庫"""
        now = time.time()
        now_dt = datetime.now()
        time_str_folder = now_dt.strftime("%Y%m%d_%H%M%S")
        time_str_db = now_dt.strftime("%Y-%m-%d %H:%M:%S")

        is_same_url = (qr_content == self.last_scan_state["url"])
        is_within_time = ((now - self.last_scan_state["timestamp"]) <= GROUP_TIMEOUT_SECONDS)

        if is_same_url and is_within_time and self.last_scan_state["folder_path"]:
            target_folder = self.last_scan_state["folder_path"]
        else:
            safe_name = self.sanitize_folder_name(qr_content)
            folder_name = f"{time_str_folder}_{safe_name}"
            target_folder = os.path.join(BASE_SAVE_DIR, folder_name)
            os.makedirs(target_folder, exist_ok=True)

        self.last_scan_state["url"] = qr_content
        self.last_scan_state["timestamp"] = now
        self.last_scan_state["folder_path"] = target_folder

        img_filename = f"img_{now_dt.strftime('%H%M%S_%f')[:-3]}.jpg"
        img_full_path = os.path.join(target_folder, img_filename)

        with open(img_full_path, "wb") as f:
            f.write(image_bytes)

        # 若資料庫中已有相同內容的 AI 概要，自動繼承避免重複消耗 API
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT ai_summary FROM qr_logs WHERE qr_content = ? AND ai_summary != '' LIMIT 1",
            (qr_content,)
        )
        row = cursor.fetchone()
        existing_summary = row[0] if row else ""

        cursor.execute('''
            INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage, ai_summary)
            VALUES (?, 'SUCCESS', ?, ?, ?, ?)
        ''', (time_str_db, qr_content, img_full_path, stage, existing_summary))
        conn.commit()
        conn.close()

    def save_failed_record(self, image_bytes: bytes, reason: str):
        """儲存解碼失敗的圖片至獨立資料夾，並將失敗原因寫入資料庫"""
        now_dt = datetime.now()
        time_str_db = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        img_full_path = ""

        if image_bytes:
            img_filename = f"fail_{now_dt.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{reason}.jpg"
            img_full_path = os.path.join(FAILED_SAVE_DIR, img_filename)
            with open(img_full_path, "wb") as f:
                f.write(image_bytes)

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage, ai_summary)
            VALUES (?, 'FAILED', '', ?, ?, '')
        ''', (time_str_db, img_full_path, reason))
        conn.commit()
        conn.close()

    def try_all_decoders(self, gray_img):
        """雙引擎解碼：優先使用容錯率極高的 zxing-cpp，再輔以 OpenCV"""
        results = zxingcpp.read_barcodes(gray_img)
        if results:
            return results[0].text

        data, _, _ = self.qr_detector.detectAndDecode(gray_img)
        if data:
            return data
        return None

    def process_and_decode(self, image_bytes: bytes) -> bool:
        """針對低解析度、低對比糊化影像優化的 4 階段解碼管線"""
        if not image_bytes:
            self.save_failed_record(b"", "PACKET_LOSS")
            return False

        nparr = np.frombuffer(image_bytes, np.uint8)
        img = cv2.imdecode(nparr, cv2.IMREAD_GRAYSCALE)
        if img is None:
            self.save_failed_record(image_bytes, "圖片接收失敗")
            return False

        # 第 1 關：原圖雙引擎直解
        res = self.try_all_decoders(img)
        if res:
            self.save_success_record(image_bytes, res, "原圖")
            return True

        # 第 2 關：3倍 Lanczos4 放大 + 強效銳化
        enlarged = cv2.resize(img, None, fx=3.0, fy=3.0, interpolation=cv2.INTER_LANCZOS4)
        gaussian_blur = cv2.GaussianBlur(enlarged, (0, 0), 2.0)
        unsharp = cv2.addWeighted(enlarged, 2.0, gaussian_blur, -1.0, 0)
        res = self.try_all_decoders(unsharp)
        if res:
            self.save_success_record(image_bytes, res, "3倍放大+銳化")
            return True

        # 第 3 關：大津法全域自動二值化
        _, otsu_thresh = cv2.threshold(unsharp, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
        res = self.try_all_decoders(otsu_thresh)
        if res:
            self.save_success_record(image_bytes, res, "Otsu二值化")
            return True

        # 第 4 關：自適應局部二值化
        adaptive_thresh = cv2.adaptiveThreshold(
            unsharp, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY, 41, 5
        )
        res = self.try_all_decoders(adaptive_thresh)
        if res:
            self.save_success_record(image_bytes, res, "自適應二值化")
            return True

        self.save_failed_record(image_bytes, "未偵測到有效 QR Code")
        return False
class BLEWorkerService:
    """在背景獨立執行緒中運行 asyncio 迴圈，負責 BLE 連線、斷線自動重連與封包組裝"""

    def __init__(self, decoder_engine: QRDecoderEngine, on_status_change, on_new_record):
        self.engine = decoder_engine
        self.on_status_change = on_status_change  # 更新 UI 藍牙狀態的回呼函式
        self.on_new_record = on_new_record        # 通知 UI 刷新表格的回呼函式

        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self._run_event_loop, daemon=True)
        self.stop_event = asyncio.Event()

        self.img_buffer = bytearray()
        self.expected_size = 0
        self.packet_count = 0
        self.is_receiving = False
        self.current_client = None
        self.is_running = False

    def start(self):
        self.is_running = True
        self.thread.start()

    def stop(self):
        self.is_running = False
        if self.loop.is_running():
            self.loop.call_soon_threadsafe(self.stop_event.set)

    def _run_event_loop(self):
        asyncio.set_event_loop(self.loop)
        self.loop.run_until_complete(self._ble_main_loop())

    async def _send_ack(self):
        """快速回傳 ACK 讓 ESP32 繼續發送下一批封包"""
        if self.current_client and self.current_client.is_connected:
            try:
                await self.current_client.write_gatt_char(CHAR_RX, b"ACK", response=False)
            except Exception:
                pass

    async def _handle_complete_image(self, image_bytes: bytes):
        """非同步執行影像解碼、寫入資料庫並回傳指令給 ESP32"""
        self.on_status_change("⚙️ 影像解碼處理中...", "#d97706")
        success = await asyncio.to_thread(self.engine.process_and_decode, image_bytes)

        # 通知主畫面刷新表格
        self.on_new_record(success)

        if self.current_client and self.current_client.is_connected:
            command = "CMD+QR:OK\r\n" if success else "CMD+QR:FAIL\r\n"
            try:
                await self.current_client.write_gatt_char(CHAR_RX, command.encode("utf-8"), response=False)
            except Exception:
                pass

        if self.current_client and self.current_client.is_connected:
            self.on_status_change(f"💖 已連線 ({DEVICE_NAME})", "#10b981")

    def _notification_handler(self, sender, data: bytearray):
        """監聽 CHAR_IMG 傳來的圖片數據並執行批次 ACK"""
        # 1. 檢查標頭 [0xAA, 0xBB]
        if len(data) == 6 and data[0] == 0xAA and data[1] == 0xBB:
            self.expected_size = struct.unpack(">I", data[2:6])[0]
            self.img_buffer.clear()
            self.packet_count = 0
            self.is_receiving = True
            self.on_status_change(f"📦 接收影像中 (0 / {self.expected_size} B)...", "#38bdf8")
            return

        # 2. 檢查結尾 [0xCC, 0xDD]
        if len(data) == 2 and data[0] == 0xCC and data[1] == 0xDD:
            if self.is_receiving:
                received_len = len(self.img_buffer)
                self.is_receiving = False

                if received_len == self.expected_size:
                    complete_data = bytes(self.img_buffer)
                    asyncio.create_task(self._handle_complete_image(complete_data))
                else:
                    asyncio.create_task(self._handle_complete_image(b""))

                self.img_buffer.clear()
            return

        # 3. 接收圖片碎片並觸發 ACK
        if self.is_receiving:
            self.img_buffer.extend(data)
            self.packet_count += 1
            if self.packet_count % 8 == 0:
                self.on_status_change(
                    f"⏳ 接收中 ({len(self.img_buffer)} / {self.expected_size} B)", "#38bdf8"
                )
            if self.packet_count % 4 == 0 or len(self.img_buffer) >= self.expected_size:
                asyncio.create_task(self._send_ack())

    async def _ble_main_loop(self):
        """持續掃描並維持 BLE 連線，斷線後自動重試"""
        while self.is_running and not self.stop_event.is_set():
            try:
                self.on_status_change(f"🔍 搜尋 {DEVICE_NAME}...", "#facc15")
                device = await BleakScanner.find_device_by_filter(
                    lambda d, adv: adv.local_name == DEVICE_NAME,
                    timeout=5.0
                )

                if not device:
                    await asyncio.sleep(1.5)
                    continue

                self.on_status_change(f"🔗 連線中 [{device.address}]...", "#38bdf8")
                async with BleakClient(device) as client:
                    self.current_client = client
                    if client.is_connected:
                        self.on_status_change(
                            f"💖 已連線 ({DEVICE_NAME} | MTU:{client.mtu_size})", "#10b981"
                        )
                        await client.start_notify(CHAR_IMG, self._notification_handler)

                        while client.is_connected and self.is_running and not self.stop_event.is_set():
                            await asyncio.sleep(0.5)

            except Exception:
                self.on_status_change("⚠️ 藍牙連線異常，準備重連...", "#f87171")
                await asyncio.sleep(2.0)
            finally:
                self.current_client = None
                self.is_receiving = False


class QRScannerApp:
    """整合藍牙接收狀態與 SQLite / Gemini AI 資料庫檢視的桌面主程式"""

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("ESP32-S3 智慧 QR Code 掃描接收與 Gemini AI 分析系統")
        self.root.geometry("1240x740")
        self.root.configure(bg="#f1f5f9")

        self.search_var = tk.StringVar()
        self.filter_status_var = tk.StringVar(value="ALL")
        self.stats_var = tk.StringVar(value="載入中...")
        self.ble_status_var = tk.StringVar(value="⏳ 初始化藍牙服務...")

        self.current_img_path = ""
        self.current_content = ""
        self.current_rec_id = None
        self.is_speaking = False

        self.sort_col = "id"
        self.sort_desc = True
        self.col_titles = {
            "id": "ID",
            "time": "掃描時間",
            "status": "狀態",
            "content": "解碼內容 / 網址",
            "stage": "觸發階段 / 失敗原因",
            "summary": "AI 內容概要"
        }

        # 初始化解碼與資料庫引擎
        self.engine = QRDecoderEngine()

        # 建構畫面並載入歷史資料
        self.build_ui()
        self.load_data()

        # 啟動背景藍牙服務
        self.ble_service = BLEWorkerService(
            decoder_engine=self.engine,
            on_status_change=self.update_ble_status_threadsafe,
            on_new_record=self.on_ble_new_record_threadsafe
        )
        self.ble_service.start()

        self.root.protocol("WM_DELETE_WINDOW", self.on_closing)

    def update_ble_status_threadsafe(self, text: str, color: str):
        self.root.after(0, lambda: self._apply_ble_status(text, color))

    def _apply_ble_status(self, text: str, color: str):
        self.ble_status_var.set(text)
        self.ble_status_label.configure(fg=color)

    def on_ble_new_record_threadsafe(self, success: bool):
        """當背景收到新掃描並寫入 DB 後，自動刷新主畫面表格"""
        self.root.after(0, self.load_data)

    def build_ui(self):
        # 1. 頂部工具、搜尋與藍牙狀態列
        top_bar = tk.Frame(self.root, bg="#0f172a", padx=15, pady=12)
        top_bar.pack(fill=tk.X)

        tk.Label(
            top_bar, text="🔍 搜尋：", bg="#0f172a", fg="#f8fafc",
            font=("Microsoft JhengHei", 10, "bold")
        ).pack(side=tk.LEFT)

        search_entry = tk.Entry(
            top_bar, textvariable=self.search_var, width=18,
            font=("Microsoft JhengHei", 10)
        )
        search_entry.pack(side=tk.LEFT, padx=(5, 10))
        search_entry.bind("<KeyRelease>", lambda e: self.load_data())

        for text, val in [("全部", "ALL"), ("✅ 成功", "SUCCESS"), ("❌ 失敗", "FAILED")]:
            tk.Radiobutton(
                top_bar, text=text, variable=self.filter_status_var, value=val,
                command=self.load_data, bg="#0f172a", fg="#e2e8f0",
                selectcolor="#334155", activebackground="#0f172a", activeforeground="white",
                font=("Microsoft JhengHei", 9, "bold")
            ).pack(side=tk.LEFT, padx=3)

        self.group_mode_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            top_bar, text="📂 同內容堆疊", variable=self.group_mode_var,
            command=self.load_data, bg="#0f172a", fg="#38bdf8",
            selectcolor="#334155", activebackground="#0f172a", activeforeground="#38bdf8",
            font=("Microsoft JhengHei", 9, "bold")
        ).pack(side=tk.LEFT, padx=(8, 10))

        # 藍牙即時連線狀態徽章
        self.ble_status_label = tk.Label(
            top_bar, textvariable=self.ble_status_var, bg="#1e293b", fg="#facc15",
            font=("Microsoft JhengHei", 9, "bold"), padx=10, pady=4, relief=tk.RIDGE
        )
        self.ble_status_label.pack(side=tk.LEFT, padx=5)

        # 右側操作按鈕
        tk.Button(
            top_bar, text="📊 匯出 CSV", command=self.export_csv,
            bg="#2563eb", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, padx=10, pady=4, cursor="hand2"
        ).pack(side=tk.RIGHT, padx=3)

        tk.Button(
            top_bar, text="🗑️ 批量刪除", command=self.delete_selected,
            bg="#dc2626", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, padx=10, pady=4, cursor="hand2"
        ).pack(side=tk.RIGHT, padx=3)

        tk.Button(
            top_bar, text="🔢 重排 ID", command=self.resequence_ids,
            bg="#d97706", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, padx=10, pady=4, cursor="hand2"
        ).pack(side=tk.RIGHT, padx=3)

        tk.Button(
            top_bar, text="🔄 重新整理", command=self.load_data,
            bg="#059669", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, padx=10, pady=4, cursor="hand2"
        ).pack(side=tk.RIGHT, padx=3)

        # 2. 統計與操作提示列
        stats_bar = tk.Frame(self.root, bg="#e2e8f0", padx=15, pady=7)
        stats_bar.pack(fill=tk.X)
        tk.Label(
            stats_bar, textvariable=self.stats_var, bg="#e2e8f0", fg="#1e293b",
            font=("Microsoft JhengHei", 10, "bold")
        ).pack(side=tk.LEFT)

        tk.Label(
            stats_bar, text=f"✨ 雲端 AI：{GEMINI_MODEL}｜ 支援網址與純文字自動摘要及語音朗讀",
            bg="#e2e8f0", fg="#475569", font=("Microsoft JhengHei", 9)
        ).pack(side=tk.RIGHT)

        # 3. 主工作區與左側資料表格
        content_frame = tk.Frame(self.root, bg="#f1f5f9", padx=15, pady=15)
        content_frame.pack(fill=tk.BOTH, expand=True)

        left_frame = tk.Frame(content_frame, bg="white", bd=1, relief=tk.SOLID)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 15))

        columns = ("id", "time", "status", "content", "stage", "summary", "path")
        self.tree = ttk.Treeview(left_frame, columns=columns, show="tree headings", selectmode="extended")

        self.tree.heading("#0", text="堆疊")
        self.tree.column("#0", width=55, anchor="center", stretch=False)

        for col_key in ("id", "time", "status", "content", "stage", "summary"):
            self.tree.heading(
                col_key,
                text=self.col_titles[col_key],
                command=lambda c=col_key: self.sort_by_column(c)
            )

        self.tree.column("id", width=45, anchor="center")
        self.tree.column("time", width=135, anchor="center")
        self.tree.column("status", width=70, anchor="center")
        self.tree.column("content", width=210, anchor="w")
        self.tree.column("stage", width=110, anchor="center")
        self.tree.column("summary", width=210, anchor="w")
        self.tree.column("path", width=0, stretch=False)

        scrollbar = ttk.Scrollbar(left_frame, orient=tk.VERTICAL, command=self.tree.yview)
        self.tree.configure(yscroll=scrollbar.set)
        scrollbar.pack(side=tk.RIGHT, fill=tk.Y)
        self.tree.pack(fill=tk.BOTH, expand=True)

        self.tree.bind("<<TreeviewSelect>>", self.on_row_select)
        self.tree.bind("<Control-a>", self.select_all_rows)
        self.tree.bind("<Control-A>", self.select_all_rows)

        self.build_right_panel(content_frame)
    def build_right_panel(self, parent_frame):
        right_frame = tk.Frame(parent_frame, bg="white", bd=1, relief=tk.SOLID, width=380)
        right_frame.pack(side=tk.RIGHT, fill=tk.Y)
        right_frame.pack_propagate(False)

        tk.Label(
            right_frame, text="🖼️ 對應影像與 AI 內容概要", bg="#f8fafc", fg="#334155",
            font=("Microsoft JhengHei", 10, "bold"), pady=8
        ).pack(fill=tk.X)

        self.img_box = tk.Frame(right_frame, bg="#1e293b", width=240, height=240)
        self.img_box.pack(pady=8)
        self.img_box.pack_propagate(False)

        self.img_label = tk.Label(
            self.img_box, text="請在左側點選一筆資料", bg="#1e293b", fg="#94a3b8",
            font=("Microsoft JhengHei", 10)
        )
        self.img_label.pack(fill=tk.BOTH, expand=True)

        self.detail_text = tk.Text(
            right_frame, height=4, bg="#f8fafc", fg="#0f172a",
            font=("Consolas", 9), relief=tk.GROOVE, wrap=tk.WORD
        )
        self.detail_text.pack(fill=tk.X, padx=15, pady=(0, 8))

        tk.Label(
            right_frame, text="🤖 AI 內容概要：", bg="white", fg="#334155",
            font=("Microsoft JhengHei", 9, "bold"), anchor="w"
        ).pack(fill=tk.X, padx=15)

        self.summary_text = tk.Text(
            right_frame, height=6, bg="#fffbeb", fg="#1e293b",
            font=("Microsoft JhengHei", 9), relief=tk.GROOVE, wrap=tk.WORD
        )
        self.summary_text.pack(fill=tk.X, padx=15, pady=(2, 8))

        ai_btns = tk.Frame(right_frame, bg="white")
        ai_btns.pack(fill=tk.X, padx=15, pady=(0, 6))

        self.btn_ai_summary = tk.Button(
            ai_btns, text="✨ 生成 AI 概要", command=self.trigger_ai_summary,
            bg="#8b5cf6", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, pady=6, cursor="hand2", state=tk.DISABLED
        )
        self.btn_ai_summary.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        self.btn_tts = tk.Button(
            ai_btns, text="🔊 朗讀概要", command=self.toggle_tts,
            bg="#0284c7", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, pady=6, cursor="hand2", state=tk.DISABLED
        )
        self.btn_tts.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(4, 0))

        bottom_btns = tk.Frame(right_frame, bg="white")
        bottom_btns.pack(fill=tk.X, padx=15, pady=(0, 10))

        self.btn_copy_url = tk.Button(
            bottom_btns, text="📋 複製內容", command=self.copy_current_url,
            bg="#10b981", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, pady=5, cursor="hand2", state=tk.DISABLED
        )
        self.btn_copy_url.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 4))

        self.btn_open_folder = tk.Button(
            bottom_btns, text="📂 定位圖片", command=self.open_in_explorer,
            bg="#475569", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, pady=5, cursor="hand2", state=tk.DISABLED
        )
        self.btn_open_folder.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(4, 0))

    # ==================== Edge-TTS 語音朗讀 ====================
    def toggle_tts(self):
        if self.is_speaking:
            self.stop_tts()
            return

        text_to_read = self.summary_text.get("1.0", tk.END).strip()
        if not text_to_read or text_to_read.startswith("尚未生成 AI 概要"):
            messagebox.showinfo("提示", "目前沒有可朗讀的摘要文字。")
            return

        self.is_speaking = True
        self.btn_tts.configure(text="⏳ 語音生成中...", bg="#d97706")
        threading.Thread(target=self.tts_worker, args=(text_to_read,), daemon=True).start()

    def stop_tts(self):
        self.is_speaking = False
        try:
            ctypes.windll.winmm.mciSendStringW("close tts_audio", None, 0, None)
        except Exception:
            pass
        self.btn_tts.configure(text="🔊 朗讀概要", bg="#0284c7")

    def tts_worker(self, text: str):
        temp_path = ""
        try:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".mp3") as fp:
                temp_path = fp.name

            async def generate_audio():
                communicate = edge_tts.Communicate(text, TTS_VOICE)
                await communicate.save(temp_path)

            asyncio.run(generate_audio())
            if not self.is_speaking:
                return

            self.root.after(0, lambda: self.btn_tts.configure(text="⏹️ 停止朗讀", bg="#dc2626"))

            mci = ctypes.windll.winmm.mciSendStringW
            mci("close tts_audio", None, 0, None)
            mci(f'open "{temp_path}" type mpegvideo alias tts_audio', None, 0, None)
            mci("play tts_audio", None, 0, None)

            status_buf = ctypes.create_unicode_buffer(64)
            while self.is_speaking:
                mci("status tts_audio mode", status_buf, 64, None)
                if status_buf.value != "playing":
                    break
                time.sleep(0.1)

            mci("close tts_audio", None, 0, None)

        except Exception as e:
            self.root.after(0, lambda: messagebox.showerror("語音朗讀失敗", f"無法播放語音：{str(e)}"))
        finally:
            self.is_speaking = False
            self.root.after(0, lambda: self.btn_tts.configure(text="🔊 朗讀概要", bg="#0284c7"))
            if temp_path and os.path.exists(temp_path):
                try:
                    os.remove(temp_path)
                except Exception:
                    pass

    # ==================== 表格排序、資料載入與列選取 ====================
    def sort_by_column(self, col_key: str):
        if self.sort_col == col_key:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col_key
            self.sort_desc = True
        self.load_data()

    def update_heading_arrows(self):
        for key, title in self.col_titles.items():
            if key == self.sort_col:
                arrow = " ▼" if self.sort_desc else " ▲"
                self.tree.heading(key, text=title + arrow)
            else:
                self.tree.heading(key, text=title)

    def select_all_rows(self, event=None):
        all_items = []
        for parent in self.tree.get_children():
            all_items.append(parent)
            all_items.extend(self.tree.get_children(parent))
        self.tree.selection_set(all_items)
        return "break"

    def load_data(self):
        if not os.path.exists(DB_PATH):
            self.stats_var.set(f"❌ 找不到資料庫：{DB_PATH}")
            return

        self.update_heading_arrows()
        for row in self.tree.get_children():
            self.tree.delete(row)

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        cursor.execute("SELECT COUNT(*) FROM qr_logs")
        total = next(iter(cursor.fetchone()), 0)
        cursor.execute("SELECT COUNT(*) FROM qr_logs WHERE status = 'SUCCESS'")
        succ = next(iter(cursor.fetchone()), 0)
        fail = total - succ
        rate = (succ / total * 100) if total > 0 else 0.0
        self.stats_var.set(f"資料庫總筆數: {total}  |  ✅ 成功: {succ}  |  ❌ 失敗: {fail}  |  成功率: {rate:.1f}%")

        db_col_map = {
            "id": "id",
            "time": "scan_time",
            "status": "status",
            "content": "qr_content",
            "stage": "decode_stage",
            "summary": "ai_summary"
        }
        order_field = db_col_map.get(self.sort_col, "id")
        order_dir = "DESC" if self.sort_desc else "ASC"

        keyword = f"%{self.search_var.get().strip()}%"
        status_filter = self.filter_status_var.get()

        query = (
            "SELECT id, scan_time, status, qr_content, decode_stage, COALESCE(ai_summary, ''), image_path "
            "FROM qr_logs WHERE (qr_content LIKE ? OR decode_stage LIKE ? OR scan_time LIKE ? OR ai_summary LIKE ?)"
        )
        params = [keyword, keyword, keyword, keyword]

        if status_filter != "ALL":
            query += " AND status = ?"
            params.append(status_filter)

        query += f" ORDER BY {order_field} {order_dir}"
        cursor.execute(query, params)
        records = cursor.fetchall()
        conn.close()

        if self.group_mode_var.get():
            grouped_parents = {}
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"
                if status_val == "SUCCESS" and content:
                    if content not in grouped_parents:
                        parent_iid = self.tree.insert(
                            "", tk.END, text="📦",
                            values=(rec_id, scan_time, status_tag, content, stage, summary, img_path),
                            open=False
                        )
                        grouped_parents[content] = {"iid": parent_iid, "count": 1, "base_content": content}
                    else:
                        info = grouped_parents[content]
                        info["count"] += 1
                        parent_vals = list(self.tree.item(info["iid"], "values"))
                        parent_vals[3] = f"({info['count']}筆) {info['base_content']}"
                        self.tree.item(info["iid"], text=f"📦x{info['count']}", values=parent_vals)
                        self.tree.insert(
                            info["iid"], tk.END, text="↳",
                            values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                        )
                else:
                    self.tree.insert(
                        "", tk.END, text="—",
                        values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                    )
        else:
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"
                self.tree.insert(
                    "", tk.END, text="—",
                    values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                )

    def on_row_select(self, event):
        selected = self.tree.selection()
        if not selected:
            return

        if self.is_speaking:
            self.stop_tts()

        last_item = tuple(selected)[-1]
        vals = self.tree.item(last_item, "values")
        rec_id, scan_time, status_str, display_content, stage, summary, img_path = vals

        clean_content = display_content
        if display_content.startswith("(") and "筆) " in display_content:
            clean_content = display_content.partition("筆) ")[-1]

        self.current_rec_id = rec_id
        self.current_img_path = img_path
        self.current_content = clean_content

        self.detail_text.delete("1.0", tk.END)
        self.detail_text.insert(tk.END, f"ID: {rec_id} | 時間: {scan_time} | {status_str} ({stage})\n")
        self.detail_text.insert(tk.END, f"內容: {clean_content if clean_content else '無'}")

        self.summary_text.delete("1.0", tk.END)
        self.summary_text.insert(tk.END, summary if summary else "尚未生成 AI 概要（有解碼內容即可點擊下方按鈕生成）")
        self.btn_tts.configure(state=tk.NORMAL, text="🔊 朗讀概要", bg="#0284c7")

        # 修正邏輯：只要有解碼內容（無論網址或純文字）皆可生成 AI 概要
        if clean_content:
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 生成 AI 概要", bg="#8b5cf6")
            self.btn_copy_url.configure(state=tk.NORMAL, text="📋 複製內容", bg="#10b981")
        else:
            self.btn_ai_summary.configure(state=tk.DISABLED, text="✨ 無內容無法摘要", bg="#94a3b8")
            self.btn_copy_url.configure(state=tk.DISABLED, text="📋 無內容", bg="#94a3b8")

        if img_path and os.path.exists(img_path):
            pil_img = Image.open(img_path)
            pil_img.thumbnail((236, 236), Image.Resampling.LANCZOS)
            tk_img = ImageTk.PhotoImage(pil_img)
            self.img_label.configure(image=tk_img, text="")
            self.img_label.image = tk_img
            self.btn_open_folder.configure(state=tk.NORMAL)
        else:
            self.img_label.configure(image="", text="此筆紀錄無圖片檔案")
            self.btn_open_folder.configure(state=tk.DISABLED)

    # ==================== Gemini API 生成概要 ====================
    def trigger_ai_summary(self):
        if not self.current_content or not self.current_rec_id:
            return

        target_content = self.current_content
        target_id = self.current_rec_id

        self.btn_ai_summary.configure(state=tk.DISABLED, text="⏳ 正在請 Gemini 分析內容...", bg="#6d28d9")
        self.summary_text.delete("1.0", tk.END)
        self.summary_text.insert(tk.END, "已將內容傳送至 Gemini API，正在生成摘要，請稍候...")

        threading.Thread(
            target=self.fetch_and_summarize_worker,
            args=(target_id, target_content),
            daemon=True
        ).start()

    def fetch_and_summarize_worker(self, rec_id, content: str):
        try:
            if not GEMINI_API_KEY:
                result_msg = "❌ 找不到金鑰，請確認同資料夾內的 .env 檔案是否已填入 GEMINI_API_KEY。"
            else:
                client = genai.Client(api_key=GEMINI_API_KEY)
                prompt = (
                    "請判斷下方QRCode內容，並用繁體中文寫出一段精簡的重點概要。"
                    "若內容為連結網址請先判斷是否為網頁，若是網頁請抓取主要內容後直接生成該網頁的概要，若不是網頁請直接說明該連結的類型。"
                    "若內容非連結網址請先判斷是否為可讀取的文字，若是可讀取的文字請直接生成該文字的概要，若不是可讀取的文字請直接說明該內容的類型。"
                    "輸出內容用於生成語音朗讀，不要有任何多餘的註解、Markdown符號或說明文字。\n"
                    f"QRCode內容: {content}"
                )

                response = client.models.generate_content(
                    model=GEMINI_MODEL,
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        tools=[{"url_context": {}}],
                        temperature=0.3
                    )
                )

                summary_output = (response.text or "").strip()
                result_msg = summary_output if summary_output else "⚠️ Gemini 未回傳內容"

        except Exception as e:
            result_msg = f"❌ Gemini API 呼叫失敗：{str(e)}"

        if not result_msg.startswith("❌") and not result_msg.startswith("⚠️"):
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE qr_logs SET ai_summary = ? WHERE qr_content = ?",
                (result_msg, content)
            )
            conn.commit()
            conn.close()

        self.root.after(0, self.on_ai_summary_done, rec_id, result_msg)

    def on_ai_summary_done(self, rec_id, result_msg: str):
        if str(self.current_rec_id) == str(rec_id):
            self.summary_text.delete("1.0", tk.END)
            self.summary_text.insert(tk.END, result_msg)
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 重新生成 AI 概要", bg="#8b5cf6")
        self.load_data()

    # ==================== 複製、定位、重排、刪除與匯出 ====================
    def copy_current_url(self):
        if not self.current_content:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.current_content)
        self.root.update()
        self.btn_copy_url.configure(text="✅ 已複製！", bg="#059669")
        self.root.after(1500, lambda: self.btn_copy_url.configure(text="📋 複製內容", bg="#10b981"))

    def open_in_explorer(self):
        if self.current_img_path and os.path.exists(self.current_img_path):
            abs_path = os.path.abspath(self.current_img_path)
            subprocess.run(["explorer", "/select,", abs_path])

    def resequence_ids(self):
        if not messagebox.askyesno("重排 ID 確認", "確定要將資料庫現存紀錄的 ID 重新整理為從 1 開始的連續編號嗎？"):
            return

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT scan_time, status, qr_content, image_path, decode_stage, COALESCE(ai_summary, '') "
            "FROM qr_logs ORDER BY id ASC"
        )
        rows = cursor.fetchall()

        cursor.execute("DELETE FROM qr_logs")
        cursor.execute("DELETE FROM sqlite_sequence WHERE name='qr_logs'")
        cursor.executemany(
            "INSERT INTO qr_logs (scan_time, status, qr_content, image_path, decode_stage, ai_summary) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            rows
        )
        conn.commit()
        conn.close()
        self.load_data()
        messagebox.showinfo("重排完成", f"已將 {len(rows)} 筆資料的 ID 重新整理為 1 ~ {len(rows)}！")

    def delete_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("提示", "請先在左側表格選取要刪除的資料列。")
            return

        count = len(selected)
        if not messagebox.askyesno("確認批量刪除", f"確定要刪除已選取的 {count} 筆資料庫紀錄嗎？"):
            return

        ids_to_delete = []
        paths_to_delete = []
        for item in selected:
            rec_id, _, _, _, _, _, img_path = self.tree.item(item, "values")
            ids_to_delete.append((rec_id,))
            if img_path and os.path.exists(img_path):
                paths_to_delete.append(img_path)

        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.executemany("DELETE FROM qr_logs WHERE id = ?", ids_to_delete)
        conn.commit()
        conn.close()

        deleted_files = 0
        if paths_to_delete:
            if messagebox.askyesno("同步清理圖片", f"是否也要一併刪除硬碟中對應的 {len(paths_to_delete)} 張圖片檔案？"):
                for p in paths_to_delete:
                    try:
                        os.remove(p)
                        deleted_files += 1
                    except Exception:
                        pass

        self.img_label.configure(image="", text=f"已批量刪除 {count} 筆紀錄")
        self.detail_text.delete("1.0", tk.END)
        self.summary_text.delete("1.0", tk.END)
        self.btn_ai_summary.configure(state=tk.DISABLED)
        self.btn_copy_url.configure(state=tk.DISABLED)
        self.btn_open_folder.configure(state=tk.DISABLED)
        self.btn_tts.configure(state=tk.DISABLED)
        self.load_data()
        messagebox.showinfo("刪除完成", f"已成功刪除 {count} 筆資料庫紀錄（同步清理 {deleted_files} 張圖片）。")

    def export_csv(self):
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, scan_time, status, qr_content, decode_stage, COALESCE(ai_summary, ''), image_path "
            "FROM qr_logs ORDER BY id DESC"
        )
        rows = cursor.fetchall()
        conn.close()

        filename = os.path.join(APP_DIR, f"qr_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv")
        with open(filename, mode="w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["編號", "掃描時間", "狀態", "解碼內容", "解碼階段/失敗原因", "AI內容概要", "圖片儲存路徑"])
            writer.writerows(rows)

        messagebox.showinfo("匯出完成", f"報表已成功匯出（含 AI 概要欄位）：\n{filename}")

    def on_closing(self):
        """關閉視窗時安全停止語音與背景藍牙服務"""
        self.stop_tts()
        self.ble_service.stop()
        self.root.destroy()


if __name__ == "__main__":
    root = tk.Tk()
    app = QRScannerApp(root)
    root.mainloop()
