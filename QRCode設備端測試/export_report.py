import csv
import os
import sqlite3
import subprocess
import threading
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox

from google import genai
from google.genai import types
from PIL import Image, ImageTk

import asyncio
import ctypes
import tempfile
import time
import edge_tts

# ==================== 參數配置 ====================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.path.join(SCRIPT_DIR, "qr_records.db")
ENV_PATH = os.path.join(SCRIPT_DIR, ".env")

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

# 參數配置區新增（zh-TW-HsiaoChenNeural 為台灣女聲，zh-TW-YunJheNeural 為台灣男聲）
TTS_VOICE = "zh-TW-HsiaoChenNeural"
# ==================================================

class QRDatabaseViewer:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SQLite QR Code 資料庫檢視器 (整合 Gemini AI 網頁概要)")
        self.root.geometry("1200x720")
        self.root.configure(bg="#f1f5f9")

        self.search_var = tk.StringVar()
        self.filter_status_var = tk.StringVar(value="ALL")
        self.stats_var = tk.StringVar(value="載入中...")
        self.current_img_path = ""
        self.current_content = ""
        self.current_rec_id = None

        self.sort_col = "id"
        self.sort_desc = True
        self.col_titles = {
            "id": "ID",
            "time": "掃描時間",
            "status": "狀態",
            "content": "解碼網址內容",
            "stage": "觸發階段 / 失敗原因",
            "summary": "AI 網頁概要"
        }

        self.ensure_db_column()
        self.build_ui()
        self.load_data()
        self.is_speaking = False

    def ensure_db_column(self):
        """自動檢查並為資料庫補上 ai_summary 欄位，保留所有歷史資料"""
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
        cursor.execute("PRAGMA table_info(qr_logs)")
        columns = [row[1] for row in cursor.fetchall()]
        if "ai_summary" not in columns:
            cursor.execute("ALTER TABLE qr_logs ADD COLUMN ai_summary TEXT DEFAULT ''")
        conn.commit()
        conn.close()

    def build_ui(self):
        # 1. 頂部工具與搜尋列
        top_bar = tk.Frame(self.root, bg="#0f172a", padx=15, pady=12)
        top_bar.pack(fill=tk.X)

        tk.Label(
            top_bar, text="🔍 搜尋：", bg="#0f172a", fg="#f8fafc",
            font=("Microsoft JhengHei", 10, "bold")
        ).pack(side=tk.LEFT)

        search_entry = tk.Entry(
            top_bar, textvariable=self.search_var, width=20,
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

        # 新增：同網址堆疊顯示勾選框
        self.group_mode_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            top_bar, text="📂 同網址堆疊", variable=self.group_mode_var,
            command=self.load_data, bg="#0f172a", fg="#38bdf8",
            selectcolor="#334155", activebackground="#0f172a", activeforeground="#38bdf8",
            font=("Microsoft JhengHei", 9, "bold")
        ).pack(side=tk.LEFT, padx=(10, 5))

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
            stats_bar, text="✨ 雲端 AI：Gemini 3.5 Flash Lite｜ 點擊堆疊列左側 ▶ 可展開同網址歷史",
            bg="#e2e8f0", fg="#475569", font=("Microsoft JhengHei", 9)
        ).pack(side=tk.RIGHT)

        # 3. 主工作區與左側資料表格（改用 tree headings 顯示階層展開箭頭）
        content_frame = tk.Frame(self.root, bg="#f1f5f9", padx=15, pady=15)
        content_frame.pack(fill=tk.BOTH, expand=True)

        left_frame = tk.Frame(content_frame, bg="white", bd=1, relief=tk.SOLID)
        left_frame.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 15))

        columns = ("id", "time", "status", "content", "stage", "summary", "path")
        self.tree = ttk.Treeview(left_frame, columns=columns, show="tree headings", selectmode="extended")

        # #0 欄位用於顯示堆疊展開按鈕 (▶ / ▼)
        self.tree.heading("#0", text="堆疊")
        self.tree.column("#0", width=55, anchor="center", stretch=False)

        for col_key in ("id", "time", "status", "content", "stage", "summary"):
            self.tree.heading(
                col_key,
                text=self.col_titles[col_key],
                command=lambda c=col_key: self.sort_by_column(c)
            )

        self.tree.column("id", width=45, anchor="center")
        self.tree.column("time", width=130, anchor="center")
        self.tree.column("status", width=70, anchor="center")
        self.tree.column("content", width=200, anchor="w")
        self.tree.column("stage", width=105, anchor="center")
        self.tree.column("summary", width=200, anchor="w")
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
            right_frame, text="🖼️ 對應影像與本地 AI 網頁概要", bg="#f8fafc", fg="#334155",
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
            right_frame, text="🤖 AI 網頁內容概要：", bg="white", fg="#334155",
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
            bottom_btns, text="📋 複製網址", command=self.copy_current_url,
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
    def toggle_tts(self):
        """切換開始朗讀或停止朗讀"""
        if self.is_speaking:
            self.stop_tts()
            return

        text_to_read = self.summary_text.get("1.0", tk.END).strip()
        if not text_to_read or text_to_read.startswith("尚未生成 AI 概要"):
            messagebox.showinfo("提示", "目前沒有可朗讀的摘要文字。")
            return

        self.is_speaking = True
        self.btn_tts.configure(text="⏳ 語音生成中...", bg="#d97706")

        threading.Thread(
            target=self.tts_worker,
            args=(text_to_read,),
            daemon=True
        ).start()

    def stop_tts(self):
        """停止播放並重置狀態"""
        self.is_speaking = False
        ctypes.windll.winmm.mciSendStringW("close tts_audio", None, 0, None)
        self.btn_tts.configure(text="🔊 朗讀概要", bg="#0284c7")

    def tts_worker(self, text: str):
        """背景執行緒：呼叫 edge-tts 生成 MP3 並透過 Windows 內建介面播放"""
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

    def resequence_ids(self):
        """將現存資料的 ID 重新整理為 1, 2, 3... 連續編號，消除空號"""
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

        # 模式 A：開啟「同網址堆疊」顯示
        if self.group_mode_var.get():
            grouped_parents = {}
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"
                # 只有成功的非空網址才進行同網址堆疊；失敗紀錄保持獨立列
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
                        # 更新父節點顯示累計筆數
                        parent_vals = list(self.tree.item(info["iid"], "values"))
                        parent_vals[3] = f"({info['count']}筆) {info['base_content']}"
                        self.tree.item(info["iid"], text=f"📦x{info['count']}", values=parent_vals)
                        # 將重複掃描的紀錄堆疊為子節點
                        self.tree.insert(
                            info["iid"], tk.END, text="↳",
                            values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                        )
                else:
                    self.tree.insert(
                        "", tk.END, text="—",
                        values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                    )
        # 模式 B：平鋪顯示所有獨立 ID
        else:
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"
                self.tree.insert("", tk.END, text="—", values=(rec_id, scan_time, status_tag, content, stage, summary, img_path))

    def on_row_select(self, event):
        selected = self.tree.selection()
        if not selected:
            return

        if self.is_speaking:
            self.stop_tts()


        last_item = tuple(selected)[-1]
        vals = self.tree.item(last_item, "values")
        rec_id, scan_time, status_str, display_content, stage, summary, img_path = vals

        # 還原純淨網址（去除堆疊前綴如 "(5筆) "）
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
        self.summary_text.insert(tk.END, summary if summary else "尚未生成 AI 概要（若為網址可點擊下方按鈕生成）")
        self.btn_tts.configure(state=tk.NORMAL, text="🔊 朗讀概要", bg="#0284c7")

        is_url = clean_content.startswith("http://") or clean_content.startswith("https://")
        if is_url:
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 抓取網頁並生成 AI 概要", bg="#8b5cf6")
        else:
            self.btn_ai_summary.configure(state=tk.DISABLED, text="✨ 非網頁連結無法摘要", bg="#94a3b8")

        if clean_content:
            self.btn_copy_url.configure(state=tk.NORMAL, text="📋 複製網址", bg="#10b981")
        else:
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
    
    def trigger_ai_summary(self):
        if not self.current_content or not self.current_rec_id:
            return

        target_url = self.current_content
        target_id = self.current_rec_id

        self.btn_ai_summary.configure(state=tk.DISABLED, text="⏳ 正在抓取網頁並請 AI 閱讀中...", bg="#6d28d9")
        self.summary_text.delete("1.0", tk.END)
        self.summary_text.insert(tk.END, "連線網頁並呼叫本地模型生成摘要，請稍候...")

        threading.Thread(
            target=self.fetch_and_summarize_worker,
            args=(target_id, target_url),
            daemon=True
        ).start()

    # ==================== Gemini API 直接讀網址生成概要 ====================
    def trigger_ai_summary(self):
        if not self.current_content or not self.current_rec_id:
            return

        target_url = self.current_content
        target_id = self.current_rec_id

        self.btn_ai_summary.configure(state=tk.DISABLED, text="⏳ 正在請 Gemini 讀取網頁...", bg="#6d28d9")
        self.summary_text.delete("1.0", tk.END)
        self.summary_text.insert(tk.END, "已將網址傳送至 Gemini API，正在生成摘要，請稍候...")

        threading.Thread(
            target=self.fetch_and_summarize_worker,
            args=(target_id, target_url),
            daemon=True
        ).start()

    def fetch_and_summarize_worker(self, rec_id, url: str):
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
                    f"QRCode內容: {url}"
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

        # 同步更新所有相同網址的紀錄
        if not result_msg.startswith("❌") and not result_msg.startswith("⚠️"):
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE qr_logs SET ai_summary = ? WHERE qr_content = ?",
                (result_msg, url)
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

    # ==================== 複製、定位、批量刪除與匯出 ====================
    def copy_current_url(self):
        if not self.current_content:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.current_content)
        self.root.update()
        self.btn_copy_url.configure(text="✅ 已複製！", bg="#059669")
        self.root.after(1500, lambda: self.btn_copy_url.configure(text="📋 複製網址", bg="#10b981"))

    def open_in_explorer(self):
        if self.current_img_path and os.path.exists(self.current_img_path):
            abs_path = os.path.abspath(self.current_img_path)
            subprocess.run(["explorer", "/select,", abs_path])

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

        db_target = getattr(self, "db_path", DB_PATH)
        conn = sqlite3.connect(db_target)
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
        self.load_data()
        self.btn_tts.configure(state=tk.DISABLED)
        messagebox.showinfo("刪除完成", f"已成功刪除 {count} 筆資料庫紀錄（同步清理 {deleted_files} 張圖片）。")

    def export_csv(self):
        db_target = getattr(self, "db_path", DB_PATH)
        conn = sqlite3.connect(db_target)
        cursor = conn.cursor()
        cursor.execute(
            "SELECT id, scan_time, status, qr_content, decode_stage, COALESCE(ai_summary, ''), image_path "
            "FROM qr_logs ORDER BY id DESC"
        )
        rows = cursor.fetchall()
        conn.close()

        filename = f"qr_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        with open(filename, mode="w", newline="", encoding="utf-8-sig") as f:
            writer = csv.writer(f)
            writer.writerow(["編號", "掃描時間", "狀態", "解碼網址內容", "解碼階段/失敗原因", "AI網頁概要", "圖片儲存路徑"])
            writer.writerows(rows)

        messagebox.showinfo("匯出完成", f"報表已成功匯出（含 AI 概要欄位）：\n{filename}")

if __name__ == "__main__":
    root = tk.Tk()
    app = QRDatabaseViewer(root)
    root.mainloop()
