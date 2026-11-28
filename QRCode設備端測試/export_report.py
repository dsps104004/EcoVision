import csv
import os
import sqlite3
import subprocess
import threading
from datetime import datetime
import tkinter as tk
from tkinter import ttk, messagebox

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageTk

# ==================== 參數配置 ====================
DB_PATH = "qr_records.db"
OLLAMA_API_URL = "http://localhost:11434/api/generate"
OLLAMA_MODEL = "qwen2.5:1.5b"  # 可依需求改為 llama3.2:1b 或 gemma2:2b
# ==================================================

class QRDatabaseViewer:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("SQLite QR Code 資料庫檢視器 (整合本地 AI 網頁概要)")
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

    def ensure_db_column(self):
        """自動檢查並為舊資料庫補上 ai_summary 欄位，保留所有歷史資料"""
        if not os.path.exists(DB_PATH):
            return
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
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
            stats_bar, text=f"🤖 本地 AI：{OLLAMA_MODEL} ｜ 點擊堆疊列左側 ▶ 可展開同網址歷史",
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

        self.btn_ai_summary = tk.Button(
            right_frame, text="✨ 抓取網頁並生成 AI 概要", command=self.trigger_ai_summary,
            bg="#8b5cf6", fg="white", font=("Microsoft JhengHei", 9, "bold"),
            relief=tk.FLAT, pady=6, cursor="hand2", state=tk.DISABLED
        )
        self.btn_ai_summary.pack(fill=tk.X, padx=15, pady=(0, 6))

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

    def fetch_and_summarize_worker(self, rec_id, url: str):
        try:
            headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"}
            resp = requests.get(url, headers=headers, timeout=10)
            resp.encoding = resp.apparent_encoding

            soup = BeautifulSoup(resp.text, "html.parser")
            for tag in soup(["script", "style", "nav", "footer", "header", "aside"]):
                tag.decompose()

            title = soup.title.string.strip() if soup.title and soup.title.string else "無標題"
            body_text = " ".join(soup.get_text(separator=" ").split())
            trimmed_text = body_text[:1500]

            if len(trimmed_text) < 20:
                result_msg = f"【{title}】網頁內容過少或需登入/JavaScript 渲染，無法萃取正文。"
            else:
                prompt = (
                    f"請用繁體中文，針對以下網頁內容寫出一段 60 到 100 字以內的精簡重點概要（直接輸出結論，不要廢話）：\n"
                    f"網頁標題：{title}\n"
                    f"網頁內文：{trimmed_text}"
                )
                ai_resp = requests.post(
                    OLLAMA_API_URL,
                    json={
                        "model": OLLAMA_MODEL,
                        "prompt": prompt,
                        "stream": False,
                        "options": {"temperature": 0.3}
                    },
                    timeout=30
                )
                ai_resp.raise_for_status()
                summary_output = ai_resp.json().get("response", "").strip()
                result_msg = f"【{title}】\n{summary_output}"

        except requests.exceptions.ConnectionError:
            result_msg = "❌ 無法連線至本地 Ollama 服務，請確認已在背景啟動 Ollama。"
        except Exception as e:
            result_msg = f"❌ 網頁抓取或 AI 生成失敗：{str(e)}"

        if not result_msg.startswith("❌"):
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            cursor.execute("UPDATE qr_logs SET ai_summary = ? WHERE id = ?", (result_msg, rec_id))
            conn.commit()
            conn.close()

        self.root.after(0, self.on_ai_summary_done, rec_id, result_msg)

    def on_ai_summary_done(self, rec_id, result_msg: str):
        if str(self.current_rec_id) == str(rec_id):
            self.summary_text.delete("1.0", tk.END)
            self.summary_text.insert(tk.END, result_msg)
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 重新生成 AI 概要", bg="#8b5cf6")
        self.load_data()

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
