# ==================== 參數配置 ====================
"""
本模組負責將 QRCode 設備端的資料庫紀錄匯出為報表，並可透過 OLLAMA API 產生摘要說明。
"""

# 標準模組
import csv          # CSV 檔案處理
import os           # 作業系統介面
import sqlite3      # SQLite 資料庫連線
import subprocess   # 執行子程序
import threading    # 執行緒處理
from datetime import datetime  # 時間格式

# GUI
import tkinter as tk
from tkinter import ttk, messagebox

# 第三方模組
import requests          # HTTP 請求
from bs4 import BeautifulSoup  # HTML 解析
from PIL import Image, ImageTk     # 圖像處理

# ==================== 常數設定 ====================
DB_PATH = "qr_records.db"                  # 資料庫檔案路徑
OLLAMA_API_URL = "http://localhost:11434/api/generate"  # OLLAMA 生成 API
OLLAMA_MODEL = "qwen2.5:1.5b"  # 可依需求改為 llama3.2:1b 或 gemma2:2b
# ==================================================

class QRDatabaseViewer:
    def __init__(self, root: tk.Tk):
        """初始化主窗口，設定 UI、資料庫欄位與資料載入。
        參數:
            root (tk.Tk): 主視窗實例
        回傳:
            None
        """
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
        """
        確保 qr_logs 資料表中存在 ai_summary 欄位。
        若資料庫不存在，直接返回。
        若資料表未包含 ai_summary 欄位，則新增此欄位並設為空字串預設值。
        參數:
            self: 本類別實例
        回傳值:
            None
        """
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
        """
        建立使用者介面（UI）。
        包含頂部工具列、統計列、資料表格以及右側控制面板。
        """
        # 1. 頂部工具列與搜尋功能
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

        # 同網址堆疊勾選框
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
        """
        建立右側面板，包含影像顯示區、細節文字區、AI 網頁內容摘要以及操作按鈕。
        @param parent_frame: 父容器。
        @return: None。
        """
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
        """排序資料表，按指定欄位 col_key。
        若已是相同欄位則反轉升降序；否則設為升序。
        參數:
            col_key (str): 要排序的欄位 key。
        回傳值: 無。
        """
        if self.sort_col == col_key:
            self.sort_desc = not self.sort_desc
        else:
            self.sort_col = col_key
            self.sort_desc = True
        self.load_data()

    def update_heading_arrows(self):
        """更新樹狀顯示表頭箭頭，顯示目前排序方向。"""
        for key, title in self.col_titles.items():
            if key == self.sort_col:
                arrow = " ▼" if self.sort_desc else " ▲"
                self.tree.heading(key, text=title + arrow)
            else:
                self.tree.heading(key, text=title)

    def select_all_rows(self, event=None):
        """全選樹狀顯示表格內所有列。
        參數:
            event: 事件參數，默認為 None。
        回傳值:
            "break" 以阻止事件繼續傳遞。
        """
        all_items = []
        for parent in self.tree.get_children():
            all_items.append(parent)
            all_items.extend(self.tree.get_children(parent))
        self.tree.selection_set(all_items)
        return "break"

    def resequence_ids(self):
        """將資料庫 qr_logs 的 ID 重新編號為連續 1,2,3…，消除空號。
        先詢問使用者確認，若同意則執行：
        1. 讀取全部紀錄，排序依 id 升序。
        2. 刪除表格與序列。
        3. 再插入資料，保持原有順序。
        4. 重新載入資料表並顯示完成訊息。
        """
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
        """
        讀取資料庫，更新顯示統計與樹狀結構。
        參數：無
        回傳值：無（直接更新 UI）
        """
        # 若資料庫不存在，顯示錯誤並結束
        if not os.path.exists(DB_PATH):
            self.stats_var.set(f"❌ 找不到資料庫：{DB_PATH}")
            return

        # 更新標題箭頭並清空現有樹狀資料
        self.update_heading_arrows()
        for row in self.tree.get_children():
            self.tree.delete(row)

        # 連線至 SQLite 資料庫
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()

        # 取得總筆數、成功筆數、失敗筆數及成功率
        cursor.execute("SELECT COUNT(*) FROM qr_logs")
        total = next(iter(cursor.fetchone()), 0)
        cursor.execute("SELECT COUNT(*) FROM qr_logs WHERE status = 'SUCCESS'")
        succ = next(iter(cursor.fetchone()), 0)
        fail = total - succ
        rate = (succ / total * 100) if total > 0 else 0.0
        self.stats_var.set(
            f"資料庫總筆數: {total}  |  ✅ 成功: {succ}  |  ❌ 失敗: {fail}  |  成功率: {rate:.1f}%"
        )

        # 資料庫欄位對應映射（用於排序）
        db_col_map = {
            "id": "id",
            "time": "scan_time",
            "status": "status",
            "content": "qr_content",
            "stage": "decode_stage",
            "summary": "ai_summary",
        }
        order_field = db_col_map.get(self.sort_col, "id")
        order_dir = "DESC" if self.sort_desc else "ASC"

        # 搜尋關鍵字與狀態篩選
        keyword = f"%{self.search_var.get().strip()}%"
        status_filter = self.filter_status_var.get()

        # 建立 SQL 查詢字串與參數
        query = (
            "SELECT id, scan_time, status, qr_content, decode_stage, "
            "COALESCE(ai_summary, ''), image_path "
            "FROM qr_logs "
            "WHERE (qr_content LIKE ? OR decode_stage LIKE ? OR scan_time LIKE ? OR ai_summary LIKE ?)"
        )
        params = [keyword, keyword, keyword, keyword]

        if status_filter != "ALL":
            query += " AND status = ?"
            params.append(status_filter)

        query += f" ORDER BY {order_field} {order_dir}"
        cursor.execute(query, params)
        records = cursor.fetchall()
        conn.close()

        # ---------- 模式 A：同網址堆疊 ----------
        if self.group_mode_var.get():
            grouped_parents = {}
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"

                # 只對成功且非空網址進行堆疊；失敗紀錄保持獨立列
                if status_val == "SUCCESS" and content:
                    if content not in grouped_parents:
                        # 新增父節點
                        parent_iid = self.tree.insert(
                            "", tk.END,
                            text="📦",
                            values=(rec_id, scan_time, status_tag, content, stage, summary, img_path),
                            open=False
                        )
                        grouped_parents[content] = {
                            "iid": parent_iid,
                            "count": 1,
                            "base_content": content
                        }
                    else:
                        info = grouped_parents[content]
                        info["count"] += 1
                        # 更新父節點顯示累計筆數
                        parent_vals = list(self.tree.item(info["iid"], "values"))
                        parent_vals[3] = f"({info['count']}筆) {info['base_content']}"
                        self.tree.item(info["iid"], text=f"📦x{info['count']}", values=parent_vals)
                        # 新增子節點
                        self.tree.insert(
                            info["iid"], tk.END,
                            text="↳",
                            values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                        )
                else:
                    # 失敗或非網址紀錄直接顯示
                    self.tree.insert(
                        "", tk.END,
                        text="—",
                        values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                    )

        # ---------- 模式 B：平鋪顯示 ----------
        else:
            for rec_id, scan_time, status_val, content, stage, summary, img_path in records:
                status_tag = "✅ 成功" if status_val == "SUCCESS" else "❌ 失敗"
                self.tree.insert(
                    "", tk.END,
                    text="—",
                    values=(rec_id, scan_time, status_tag, content, stage, summary, img_path)
                )
    
    def on_row_select(self, event):
        """
        功能: 於使用者在樹狀表格選擇列時，更新細節與摘要顯示區塊。
        參數:
            self  - 物件實例
            event - 事件物件
        回傳值:
            None
        """
        # 取得目前選取的項目，若無則直接結束
        selected = self.tree.selection()
        if not selected:
            return

        # 只處理最後一次選取的項目
        last_item = tuple(selected)[-1]
        vals = self.tree.item(last_item, "values")
        rec_id, scan_time, status_str, display_content, stage, summary, img_path = vals

        # 取出純淨網址（移除前綴如 "(5筆) "）
        clean_content = display_content
        if display_content.startswith("(") and "筆) " in display_content:
            clean_content = display_content.partition("筆) ")[-1]

        # 以全域變數存放目前選取的紀錄資訊
        self.current_rec_id = rec_id
        self.current_img_path = img_path
        self.current_content = clean_content

        # -------- 顯示詳細資訊 ----------
        self.detail_text.delete("1.0", tk.END)
        self.detail_text.insert(
            tk.END, f"ID: {rec_id} | 時間: {scan_time} | {status_str} ({stage})\n"
        )
        self.detail_text.insert(
            tk.END, f"內容: {clean_content if clean_content else '無'}"
        )

        # -------- 顯示 AI 摘要 ----------
        self.summary_text.delete("1.0", tk.END)
        self.summary_text.insert(
            tk.END, summary if summary else "尚未生成 AI 概要（若為網址可點擊下方按鈕生成）"
        )

        # 判斷是否為網址，並啟用/停用 AI 摘要按鈕
        is_url = clean_content.startswith("http://") or clean_content.startswith("https://")
        if is_url:
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 抓取網頁並生成 AI 概要", bg="#8b5cf6")
        else:
            self.btn_ai_summary.configure(state=tk.DISABLED, text="✨ 非網頁連結無法摘要", bg="#94a3b8")

        # 允許複製網址的按鈕狀態
        if clean_content:
            self.btn_copy_url.configure(state=tk.NORMAL, text="📋 複製網址", bg="#10b981")
        else:
            self.btn_copy_url.configure(state=tk.DISABLED, text="📋 無內容", bg="#94a3b8")

        # ---------- 顯示圖片 ----------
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
        """
        觸發 AI 摘要功能
        ----------
        無參數
        回傳值: None
        動作:
          - 若未設定網址或紀錄 ID，直接回傳
          - 進行按鈕與文本框狀態更新
          - 以背景執行緒啟動 fetch_and_summarize_worker
        """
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
        """
        網頁抓取與 AI 摘要工作執行緒
        ----------
        rec_id: int
            資料庫紀錄 ID
        url: str
            目標網址
        回傳值: None
        動作:
          - 取得網頁內容
          - 清除無關 HTML 標籤
          - 擷取標題與正文並限制長度
          - 若正文不足，生成錯誤訊息
          - 否則使用 Ollama API 生成摘要
          - 成功時寫入資料庫
          - 結果透過 Tkinter 主執行緒更新 UI
        """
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

    # 當 AI 摘要完成時執行
    def on_ai_summary_done(self, rec_id, result_msg: str):
        """
        參數:
            rec_id: 當前記錄 ID
            result_msg: AI 產生的摘要文字
        回傳值: 無
        功能: 若 ID 匹配，更新摘要文字並重置按鈕，最後載入資料
        """
        if str(self.current_rec_id) == str(rec_id):
            self.summary_text.delete("1.0", tk.END)
            self.summary_text.insert(tk.END, result_msg)
            self.btn_ai_summary.configure(state=tk.NORMAL, text="✨ 重新生成 AI 概要", bg="#8b5cf6")
        self.load_data()

    # 複製目前網址至剪貼簿
    def copy_current_url(self):
        """
        功能: 將目前內容複製到剪貼簿，並暫時改按鈕文字與顏色
        回傳值: 無
        """
        if not self.current_content:
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(self.current_content)
        self.root.update()
        self.btn_copy_url.configure(text="✅ 已複製！", bg="#059669")
        self.root.after(1500, lambda: self.btn_copy_url.configure(text="📋 複製網址", bg="#10b981"))

    # 在檔案總管中開啟並選取圖片路徑
    def open_in_explorer(self):
        """
        功能: 若圖片路徑存在，使用 Windows Explorer 以選取方式開啟
        回傳值: 無
        """
        if self.current_img_path and os.path.exists(self.current_img_path):
            abs_path = os.path.abspath(self.current_img_path)
            subprocess.run(["explorer", "/select,", abs_path])

    def delete_selected(self):
        """
        功能：批次刪除已選擇的 QRCode 記錄。
        參數：無
        回傳值：無
        """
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
        """
        功能：將 QR 代碼掃描紀錄匯出為 CSV 檔。
        參數：無
        回傳值：無
        """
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

# 程式執行入口：初始化 Tkinter 視窗並顯示 QRDatabaseViewer 應用程式。參數：無。回傳值：無。
if __name__ == "__main__":
    root = tk.Tk()
    app = QRDatabaseViewer(root)
    root.mainloop()
