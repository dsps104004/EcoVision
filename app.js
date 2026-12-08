// ==================== 1. 系統參數與 BLE UUID 配置 ====================
const BLE_CONFIG = {
    DEVICE_NAME: "XIAO-ESP32-S3",
    // Nordic UART Service (NUS) 標準主服務 UUID
    SERVICE_UUID: "6e400001-b5a3-f393-e0a9-e50e24dcca9e",
    CHAR_RX: "6e400002-b5a3-f393-e0a9-e50e24dcca9e",
    CHAR_IMG: "6e400004-b5a3-f393-e0a9-e50e24dcca9e"
};

const GEMINI_MODEL = "gemini-2.5-flash"; // 支援前端 REST API 與 url_context 的穩定版本

// 全域狀態管理
const appState = {
    records: [],
    selectedId: null,
    sortCol: "id",
    sortDesc: true,
    isSpeaking: false,
    expandedGroups: new Set(),
    bleDevice: null,
    rxChar: null,
    imgChar: null,
    imgBuffer: [],
    expectedSize: 0,
    packetCount: 0,
    isReceiving: false
};

// ==================== 2. IndexedDB 本地資料庫引擎 ====================
class LocalDatabase {
    constructor() {
        this.dbName = "ESP32_QR_Scanner_DB";
        this.storeName = "qr_logs";
        this.db = null;
    }

    async init() {
        return new Promise((resolve, reject) => {
            const request = indexedDB.open(this.dbName, 1);
            request.onupgradeneeded = (e) => {
                const db = e.target.result;
                if (!db.objectStoreNames.contains(this.storeName)) {
                    const store = db.createObjectStore(this.storeName, { keyPath: "id", autoIncrement: true });
                    store.createIndex("qr_content", "qr_content", { unique: false });
                    store.createIndex("status", "status", { unique: false });
                }
            };
            request.onsuccess = (e) => {
                this.db = e.target.result;
                resolve();
            };
            request.onerror = (e) => reject(e.target.error);
        });
    }

    async getAllRecords() {
        return new Promise((resolve, reject) => {
            const tx = this.db.transaction(this.storeName, "readonly");
            const store = tx.objectStore(this.storeName);
            const req = store.getAll();
            req.onsuccess = () => resolve(req.result || []);
            req.onerror = () => reject(req.error);
        });
    }

    async addRecord(record) {
        // 若已有相同內容的 AI 概要，自動繼承避免重複消耗 API
        if (record.status === "SUCCESS" && record.qr_content) {
            const all = await this.getAllRecords();
            const existing = all.find(r => r.qr_content === record.qr_content && r.ai_summary);
            if (existing) record.ai_summary = existing.ai_summary;
        }

        return new Promise((resolve, reject) => {
            const tx = this.db.transaction(this.storeName, "readwrite");
            const store = tx.objectStore(this.storeName);
            const req = store.add(record);
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
        });
    }

    async updateSummaryByContent(content, summary) {
        const all = await this.getAllRecords();
        const targets = all.filter(r => r.qr_content === content);
        return new Promise((resolve, reject) => {
            const tx = this.db.transaction(this.storeName, "readwrite");
            const store = tx.objectStore(this.storeName);
            targets.forEach(item => {
                item.ai_summary = summary;
                store.put(item);
            });
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        });
    }

    async deleteRecords(ids) {
        return new Promise((resolve, reject) => {
            const tx = this.db.transaction(this.storeName, "readwrite");
            const store = tx.objectStore(this.storeName);
            ids.forEach(id => store.delete(Number(id)));
            tx.oncomplete = () => resolve();
            tx.onerror = () => reject(tx.error);
        });
    }
}

const db = new LocalDatabase();

// ==================== 3. 4 階段 QR Code 影像增強解碼管線 ====================
class QRDecoderEngine {
    static formatNow() {
        const d = new Date();
        const pad = (n) => String(n).padStart(2, "0");
        return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())} ${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
    }

    static yieldThread() {
        return new Promise(resolve => setTimeout(resolve, 10));
    }

    // 雙引擎解碼：同時使用 ZXing (與 Python zxing-cpp 同源) 與 jsQR
    static tryDualDecoders(canvas) {
        // 引擎 1：jsQR
        if (typeof jsQR === "function") {
            const ctx = canvas.getContext("2d");
            const imgData = ctx.getImageData(0, 0, canvas.width, canvas.height);
            const code = jsQR(imgData.data, imgData.width, imgData.height);
            if (code && code.data) return code.data;
        }

        // 引擎 2：ZXing (容錯率極高，專治低解析與變形)
        if (typeof ZXing !== "undefined") {
            try {
                const luminanceSource = new ZXing.HTMLCanvasElementLuminanceSource(canvas);
                const binaryBitmap = new ZXing.BinaryBitmap(new ZXing.HybridBinarizer(luminanceSource));
                const reader = new ZXing.MultiFormatReader();
                const result = reader.decode(binaryBitmap);
                if (result && result.getText()) return result.getText();
            } catch (e) {
                // ZXing 未偵測到時會拋出 NotFoundException，屬正常現象
            }
        }
        return null;
    }

    // 建立帶白邊的畫布 (解決 Quiet Zone 不足問題)
    static createPaddedCanvas(source, scale = 1.0, pad = 24) {
        const w = Math.round(source.width * scale);
        const h = Math.round(source.height * scale);
        const canvas = document.createElement("canvas");
        canvas.width = w + pad * 2;
        canvas.height = h + pad * 2;
        const ctx = canvas.getContext("2d");
        ctx.fillStyle = "#FFFFFF";
        ctx.fillRect(0, 0, canvas.width, canvas.height);
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(source, pad, pad, w, h);
        return canvas;
    }

    static async decodeBytes(uint8Array) {
        const scanTime = this.formatNow();
        if (!uint8Array || uint8Array.length === 0) {
            await db.addRecord({
                scan_time: scanTime, status: "FAILED", qr_content: "",
                decode_stage: "PACKET_LOSS", ai_summary: "", image_blob: null
            });
            return false;
        }

        const blob = new Blob([uint8Array], { type: "image/jpeg" });
        const img = await this.blobToImage(blob);
        if (!img) {
            await db.addRecord({
                scan_time: scanTime, status: "FAILED", qr_content: "",
                decode_stage: "圖片接收失敗", ai_summary: "", image_blob: blob
            });
            return false;
        }

        try {
            // 第 1 關：原圖 + 自動補白邊 雙引擎直解
            const canvas1 = this.createPaddedCanvas(img, 1.0, 24);
            let res = this.tryDualDecoders(canvas1);
            if (res) {
                await this.saveSuccess(scanTime, res, "原圖(雙引擎)", blob);
                return true;
            }

            await this.yieldThread();

            // 第 2 關：對比度自動拉伸 + 2.5倍放大 + 銳化
            const maxDim = Math.max(img.width, img.height);
            const scale = maxDim < 400 ? 2.5 : 1.5;
            const canvas2 = this.createPaddedCanvas(img, scale, 30);
            const ctx2 = canvas2.getContext("2d");
            let stretched = this.applyContrastStretch(ctx2.getImageData(0, 0, canvas2.width, canvas2.height));
            let sharpened = this.applySharpen(stretched);
            ctx2.putImageData(sharpened, 0, 0);

            res = this.tryDualDecoders(canvas2);
            if (res) {
                await this.saveSuccess(scanTime, res, "對比拉伸+銳化", blob);
                return true;
            }

            await this.yieldThread();

            // 第 3 關：Otsu 大津法全域二值化
            let otsuData = this.applyOtsuThreshold(sharpened);
            ctx2.putImageData(otsuData, 0, 0);
            res = this.tryDualDecoders(canvas2);
            if (res) {
                await this.saveSuccess(scanTime, res, "Otsu二值化", blob);
                return true;
            }

            await this.yieldThread();

            // 第 4 關：自適應局部二值化
            let adaptiveData = this.applyAdaptiveThreshold(sharpened, 35, 6);
            ctx2.putImageData(adaptiveData, 0, 0);
            res = this.tryDualDecoders(canvas2);
            if (res) {
                await this.saveSuccess(scanTime, res, "自適應二值化", blob);
                return true;
            }
        } catch (err) {
            console.error("解碼例外:", err);
        }

        await db.addRecord({
            scan_time: scanTime, status: "FAILED", qr_content: "",
            decode_stage: "未偵測到有效 QR Code", ai_summary: "", image_blob: blob
        });
        return false;
    }

    static async saveSuccess(scanTime, content, stage, blob) {
        await db.addRecord({
            scan_time: scanTime, status: "SUCCESS", qr_content: content,
            decode_stage: stage, ai_summary: "", image_blob: blob
        });
    }

    static blobToImage(blob) {
        return new Promise((resolve) => {
            const url = URL.createObjectURL(blob);
            const img = new Image();
            img.onload = () => { URL.revokeObjectURL(url); resolve(img); };
            img.onerror = () => { URL.revokeObjectURL(url); resolve(null); };
            img.src = url;
        });
    }

    static toGrayscaleArray(imageData) {
        const { data, width, height } = imageData;
        const gray = new Uint8ClampedArray(width * height);
        for (let i = 0, j = 0; i < data.length; i += 4, j++) {
            gray[j] = 0.299 * data[i] + 0.587 * data[i + 1] + 0.114 * data[i + 2];
        }
        return gray;
    }

    static grayToImageData(gray, width, height) {
        const out = new ImageData(width, height);
        for (let i = 0, j = 0; j < gray.length; i += 4, j++) {
            const v = gray[j];
            out.data[i] = out.data[i + 1] = out.data[i + 2] = v;
            out.data[i + 3] = 255;
        }
        return out;
    }

    // 直方圖自動對比拉伸（將灰暗照片拉成純黑與純白）
    static applyContrastStretch(imageData) {
        const { width, height } = imageData;
        const gray = this.toGrayscaleArray(imageData);
        let min = 255, max = 0;
        for (let i = 0; i < gray.length; i++) {
            if (gray[i] < min) min = gray[i];
            if (gray[i] > max) max = gray[i];
        }
        const range = (max - min) || 1;
        const dst = new Uint8ClampedArray(gray.length);
        for (let i = 0; i < gray.length; i++) {
            dst[i] = Math.round(((gray[i] - min) / range) * 255);
        }
        return this.grayToImageData(dst, width, height);
    }

    static applySharpen(imageData) {
        const { width, height } = imageData;
        const src = this.toGrayscaleArray(imageData);
        const dst = new Uint8ClampedArray(src.length);
        for (let y = 1; y < height - 1; y++) {
            for (let x = 1; x < width - 1; x++) {
                const idx = y * width + x;
                const val = 5 * src[idx] - src[idx - 1] - src[idx + 1] - src[idx - width] - src[idx + width];
                dst[idx] = val < 0 ? 0 : (val > 255 ? 255 : val);
            }
        }
        return this.grayToImageData(dst, width, height);
    }

    static applyOtsuThreshold(imageData) {
        const { width, height } = imageData;
        const gray = this.toGrayscaleArray(imageData);
        const hist = new Array(256).fill(0);
        for (let i = 0; i < gray.length; i++) hist[gray[i]]++;

        let total = gray.length, sum = 0;
        for (let t = 0; t < 256; t++) sum += t * hist[t];

        let sumB = 0, wB = 0, maxVar = 0, threshold = 128;
        for (let t = 0; t < 256; t++) {
            wB += hist[t];
            if (wB === 0) continue;
            const wF = total - wB;
            if (wF === 0) break;
            sumB += t * hist[t];
            const mB = sumB / wB;
            const mF = (sum - sumB) / wF;
            const varBetween = wB * wF * (mB - mF) * (mB - mF);
            if (varBetween > maxVar) {
                maxVar = varBetween;
                threshold = t;
            }
        }

        const bin = new Uint8ClampedArray(gray.length);
        for (let i = 0; i < gray.length; i++) bin[i] = gray[i] >= threshold ? 255 : 0;
        return this.grayToImageData(bin, width, height);
    }

    static applyAdaptiveThreshold(imageData, blockSize = 35, C = 6) {
        const { width, height } = imageData;
        const gray = this.toGrayscaleArray(imageData);
        const integral = new Float64Array((width + 1) * (height + 1));

        for (let y = 0; y < height; y++) {
            let rowSum = 0;
            for (let x = 0; x < width; x++) {
                rowSum += gray[y * width + x];
                integral[(y + 1) * (width + 1) + (x + 1)] = integral[y * (width + 1) + (x + 1)] + rowSum;
            }
        }

        const half = Math.floor(blockSize / 2);
        const bin = new Uint8ClampedArray(gray.length);
        for (let y = 0; y < height; y++) {
            const y1 = Math.max(0, y - half);
            const y2 = Math.min(height - 1, y + half);
            for (let x = 0; x < width; x++) {
                const x1 = Math.max(0, x - half);
                const x2 = Math.min(width - 1, x + half);
                const count = (x2 - x1 + 1) * (y2 - y1 + 1);
                const sum = integral[(y2 + 1) * (width + 1) + (x2 + 1)]
                          - integral[y1 * (width + 1) + (x2 + 1)]
                          - integral[(y2 + 1) * (width + 1) + x1]
                          + integral[y1 * (width + 1) + x1];
                const mean = sum / count;
                bin[y * width + x] = gray[y * width + x] > (mean - C) ? 255 : 0;
            }
        }
        return this.grayToImageData(bin, width, height);
    }
}
// ==================== 4. Web Bluetooth 藍牙連線與封包組裝 ====================
function setBleStatus(text, colorClass) {
    const el = document.getElementById("ble-status");
    el.textContent = text;
    el.className = `bg-slate-800 border border-slate-700 text-xs font-semibold px-3 py-1.5 rounded ${colorClass}`;
}

async function connectBLE() {
    if (!navigator.bluetooth) {
        alert("❌ 您的瀏覽器不支援 Web Bluetooth！請使用電腦版 Chrome 或 Edge 瀏覽器。");
        return;
    }

    try {
        setBleStatus("🔍 請在彈出視窗選擇 XIAO-ESP32-S3...", "text-amber-300");
        const device = await navigator.bluetooth.requestDevice({
            filters: [{ namePrefix: "XIAO" }],
            optionalServices: [BLE_CONFIG.SERVICE_UUID]
        });

        appState.bleDevice = device;
        device.addEventListener("gattserverdisconnected", () => {
            setBleStatus("⚠️ 藍牙已斷線，請重新點擊連線", "text-red-400");
            appState.rxChar = null;
            appState.imgChar = null;
            appState.isReceiving = false;
        });

        setBleStatus("🔗 正在建立 GATT 連線...", "text-sky-400");
        const server = await device.gatt.connect();
        const service = await server.getPrimaryService(BLE_CONFIG.SERVICE_UUID);

        appState.rxChar = await service.getCharacteristic(BLE_CONFIG.CHAR_RX);
        appState.imgChar = await service.getCharacteristic(BLE_CONFIG.CHAR_IMG);

        await appState.imgChar.startNotifications();
        appState.imgChar.addEventListener("characteristicvaluechanged", handleBleNotification);

        setBleStatus("💖 已連線 (" + device.name + ")", "text-emerald-400");
    } catch (err) {
        console.error("BLE 錯誤詳情:", err);
        setBleStatus("❌ 失敗: " + err.message, "text-red-400");
    }
}

async function sendBleCommand(textOrBytes) {
    if (!appState.rxChar) return;
    try {
        const data = typeof textOrBytes === "string"
            ? new TextEncoder().encode(textOrBytes)
            : textOrBytes;
        if (appState.rxChar.writeValueWithoutResponse) {
            await appState.rxChar.writeValueWithoutResponse(data);
        } else {
            await appState.rxChar.writeValue(data);
        }
    } catch (e) {
        console.warn("BLE 寫入警告:", e);
    }
}

async function handleBleNotification(event) {
    const value = event.target.value;
    const data = new Uint8Array(value.buffer, value.byteOffset, value.byteLength);

    // 1. 檢查標頭 [0xAA, 0xBB] + 4 bytes Big-Endian 檔案大小
    if (data.length === 6 && data[0] === 0xAA && data[1] === 0xBB) {
        appState.expectedSize = value.getUint32(2, false);
        appState.imgBuffer = [];
        appState.packetCount = 0;
        appState.isReceiving = true;
        setBleStatus(`📦 接收影像中 (0 / ${appState.expectedSize} B)...`, "text-sky-400");
        return;
    }

    // 2. 檢查結尾 [0xCC, 0xDD]
    if (data.length === 2 && data[0] === 0xCC && data[1] === 0xDD) {
        if (appState.isReceiving) {
            appState.isReceiving = false;
            const totalLen = appState.imgBuffer.reduce((acc, chunk) => acc + chunk.length, 0);
            const fullBytes = new Uint8Array(totalLen);
            let offset = 0;
            for (const chunk of appState.imgBuffer) {
                fullBytes.set(chunk, offset);
                offset += chunk.length;
            }
            appState.imgBuffer = [];

            setBleStatus("⚙️ 影像解碼處理中...", "text-amber-400");
            const payload = (totalLen === appState.expectedSize) ? fullBytes : new Uint8Array(0);
            const success = await QRDecoderEngine.decodeBytes(payload);

            await refreshTable();
            await sendBleCommand(success ? "CMD+QR:OK\r\n" : "CMD+QR:FAIL\r\n");

            if (appState.bleDevice && appState.bleDevice.gatt.connected) {
                setBleStatus(`💖 已連線 (${BLE_CONFIG.DEVICE_NAME})`, "text-emerald-400");
            }
        }
        return;
    }

    // 3. 接收圖片碎片並批次 ACK
    if (appState.isReceiving) {
        appState.imgBuffer.push(new Uint8Array(data));
        appState.packetCount++;
        const currentLen = appState.imgBuffer.reduce((acc, c) => acc + c.length, 0);

        if (appState.packetCount % 8 === 0) {
            setBleStatus(`⏳ 接收中 (${currentLen} / ${appState.expectedSize} B)`, "text-sky-400");
        }
        if (appState.packetCount % 4 === 0 || currentLen >= appState.expectedSize) {
            sendBleCommand("ACK");
        }
    }
}
// ==================== 5. 表格渲染、分組堆疊與右側面板互動 ====================
async function refreshTable() {
    appState.records = await db.getAllRecords();
    const total = appState.records.length;
    const succ = appState.records.filter(r => r.status === "SUCCESS").length;
    const fail = total - succ;
    const rate = total > 0 ? ((succ / total) * 100).toFixed(1) : "0.0";
    document.getElementById("stats-bar").textContent =
        `資料庫總筆數: ${total}  |  ✅ 成功: ${succ}  |  ❌ 失敗: ${fail}  |  成功率: ${rate}%`;

    const keyword = document.getElementById("search-input").value.trim().toLowerCase();
    const statusFilter = document.getElementById("filter-status").value;
    const groupMode = document.getElementById("group-mode").checked;

    let filtered = appState.records.filter(r => {
        if (statusFilter !== "ALL" && r.status !== statusFilter) return false;
        if (!keyword) return true;
        return (r.qr_content || "").toLowerCase().includes(keyword) ||
               (r.decode_stage || "").toLowerCase().includes(keyword) ||
               (r.scan_time || "").toLowerCase().includes(keyword) ||
               (r.ai_summary || "").toLowerCase().includes(keyword);
    });

    filtered.sort((a, b) => {
        const valA = a[appState.sortCol] ?? "";
        const valB = b[appState.sortCol] ?? "";
        if (valA < valB) return appState.sortDesc ? 1 : -1;
        if (valA > valB) return appState.sortDesc ? -1 : 1;
        return 0;
    });

    const tbody = document.getElementById("records-tbody");
    tbody.innerHTML = "";

    if (!groupMode) {
        filtered.forEach(rec => tbody.appendChild(createRowElement(rec, false, 1)));
        return;
    }

    // 同內容堆疊分組模式
    const groups = new Map();
    const displayList = [];
    for (const rec of filtered) {
        if (rec.status === "SUCCESS" && rec.qr_content) {
            if (!groups.has(rec.qr_content)) {
                const entry = { main: rec, children: [] };
                groups.set(rec.qr_content, entry);
                displayList.push(entry);
            } else {
                groups.get(rec.qr_content).children.push(rec);
            }
        } else {
            displayList.push({ main: rec, children: [] });
        }
    }

    for (const entry of displayList) {
        const count = 1 + entry.children.length;
        const isExpanded = appState.expandedGroups.has(entry.main.qr_content);
        tbody.appendChild(createRowElement(entry.main, false, count, isExpanded));
        if (isExpanded && entry.children.length > 0) {
            entry.children.forEach(child => tbody.appendChild(createRowElement(child, true, 1)));
        }
    }
}

function createRowElement(rec, isChild, groupCount, isExpanded = false) {
    const tr = document.createElement("tr");
    const isSelected = String(appState.selectedId) === String(rec.id);
    tr.className = `cursor-pointer transition ${isSelected ? "bg-sky-100" : (isChild ? "bg-slate-50 hover:bg-slate-100" : "hover:bg-slate-50")}`;

    const statusBadge = rec.status === "SUCCESS"
        ? `<span class="text-emerald-600 font-bold">✅ 成功</span>`
        : `<span class="text-red-600 font-bold">❌ 失敗</span>`;

    let contentHtml = escapeHtml(rec.qr_content || "—");
    if (!isChild && groupCount > 1) {
        const arrow = isExpanded ? "▼" : "▶";
        contentHtml = `<span class="toggle-group inline-block bg-sky-600 text-white text-[10px] px-1.5 py-0.5 rounded mr-1 font-bold">${arrow} 📦x${groupCount}</span>` + contentHtml;
    } else if (isChild) {
        contentHtml = `<span class="text-slate-400 pl-3">↳</span> ` + contentHtml;
    }

    tr.innerHTML = `
        <td class="p-2.5 text-center" onclick="event.stopPropagation()">
            <input type="checkbox" class="row-checkbox" data-id="${rec.id}">
        </td>
        <td class="p-2.5 text-slate-500 font-mono">${rec.id}</td>
        <td class="p-2.5 font-mono text-slate-600">${rec.scan_time}</td>
        <td class="p-2.5 text-center">${statusBadge}</td>
        <td class="p-2.5 font-medium text-slate-800 max-w-xs truncate">${contentHtml}</td>
        <td class="p-2.5 text-center text-slate-600">${escapeHtml(rec.decode_stage || "")}</td>
        <td class="p-2.5 text-slate-500 max-w-xs truncate">${escapeHtml(rec.ai_summary || "")}</td>
    `;

    const toggleBtn = tr.querySelector(".toggle-group");
    if (toggleBtn) {
        toggleBtn.addEventListener("click", (e) => {
            e.stopPropagation();
            if (appState.expandedGroups.has(rec.qr_content)) {
                appState.expandedGroups.delete(rec.qr_content);
            } else {
                appState.expandedGroups.add(rec.qr_content);
            }
            refreshTable();
        });
    }

    tr.addEventListener("click", () => selectRecord(rec));
    return tr;
}

function selectRecord(rec) {
    stopTTS();
    appState.selectedId = rec.id;
    refreshTable();

    const imgEl = document.getElementById("preview-img");
    const placeholderEl = document.getElementById("preview-placeholder");
    const btnDownload = document.getElementById("btn-download-img");

    if (rec.image_blob) {
        if (imgEl.dataset.url) URL.revokeObjectURL(imgEl.dataset.url);
        const url = URL.createObjectURL(rec.image_blob);
        imgEl.src = url;
        imgEl.dataset.url = url;
        imgEl.classList.remove("hidden");
        placeholderEl.classList.add("hidden");
        btnDownload.disabled = false;
    } else {
        imgEl.classList.add("hidden");
        placeholderEl.textContent = "此筆紀錄無圖片檔案";
        placeholderEl.classList.remove("hidden");
        btnDownload.disabled = true;
    }

    const statusStr = rec.status === "SUCCESS" ? "✅ 成功" : "❌ 失敗";
    document.getElementById("detail-text").value =
        `ID: ${rec.id} | 時間: ${rec.scan_time} | ${statusStr} (${rec.decode_stage})\n內容: ${rec.qr_content || "無"}`;

    document.getElementById("summary-text").value =
        rec.ai_summary || "尚未生成 AI 概要（有解碼內容即可點擊下方按鈕生成）";

    const hasContent = Boolean(rec.qr_content);
    document.getElementById("btn-ai-summary").disabled = !hasContent;
    document.getElementById("btn-copy-content").disabled = !hasContent;
    document.getElementById("btn-tts").disabled = !Boolean(rec.ai_summary);
}

// ==================== 6. Gemini API 摘要、語音朗讀與匯出 ====================
async function generateAISummary() {
    const rec = appState.records.find(r => String(r.id) === String(appState.selectedId));
    if (!rec || !rec.qr_content) return;

    const apiKey = localStorage.getItem("GEMINI_API_KEY") || "";
    if (!apiKey) {
        document.getElementById("api-modal").classList.remove("hidden");
        document.getElementById("api-modal").classList.add("flex");
        return;
    }

    const btn = document.getElementById("btn-ai-summary");
    const summaryBox = document.getElementById("summary-text");
    btn.disabled = true;
    btn.textContent = "⏳ Gemini 分析中...";
    summaryBox.value = "已將內容傳送至 Gemini API，正在生成摘要，請稍候...";

    const prompt =
        "請判斷下方QRCode內容，並用繁體中文寫出一段精簡的重點概要。" +
        "若內容為連結網址請先判斷是否為網頁，若是網頁請抓取主要內容後直接生成該網頁的概要，若不是網頁請直接說明該連結的類型。" +
        "若內容非連結網址請先判斷是否為可讀取的文字，若是可讀取的文字請直接生成該文字的概要，若不是可讀取的文字請直接說明該內容的類型。" +
        "輸出內容用於生成語音朗讀，不要有任何多餘的註解、Markdown符號或說明文字。\n" +
        `QRCode內容: ${rec.qr_content}`;

    try {
        const url = `https://googleapis.com{GEMINI_MODEL}:generateContent?key=${encodeURIComponent(apiKey)}`;
        const response = await fetch(url, {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({
                contents: [{ parts: [{ text: prompt }] }],
                tools: [{ url_context: {} }],
                generationConfig: { temperature: 0.3 }
            })
        });

        const data = await response.json();
        if (!response.ok) throw new Error(data.error?.message || "API 請求失敗");

        const resultText = data.candidates?.[0]?.content?.parts?.[0]?.text?.trim() || "⚠️ Gemini 未回傳內容";
        summaryBox.value = resultText;

        if (!resultText.startsWith("⚠️")) {
            await db.updateSummaryByContent(rec.qr_content, resultText);
            await refreshTable();
            document.getElementById("btn-tts").disabled = false;
        }
    } catch (err) {
        summaryBox.value = `❌ Gemini API 呼叫失敗：${err.message}`;
    } finally {
        btn.disabled = false;
        btn.textContent = "✨ 重新生成 AI 概要";
    }
}

function toggleTTS() {
    if (appState.isSpeaking) {
        stopTTS();
        return;
    }
    const text = document.getElementById("summary-text").value.trim();
    if (!text || text.startsWith("尚未生成")) return;

    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "zh-TW";
    utterance.rate = 1.05;

    utterance.onstart = () => {
        appState.isSpeaking = true;
        const btn = document.getElementById("btn-tts");
        btn.textContent = "⏹️ 停止朗讀";
        btn.classList.replace("bg-sky-600", "bg-red-600");
    };
    utterance.onend = utterance.onerror = () => stopTTS();

    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(utterance);
}

function stopTTS() {
    window.speechSynthesis.cancel();
    appState.isSpeaking = false;
    const btn = document.getElementById("btn-tts");
    btn.textContent = "🔊 朗讀概要";
    btn.classList.replace("bg-red-600", "bg-sky-600");
}

function exportCSV() {
    const headers = ["編號", "掃描時間", "狀態", "解碼內容", "解碼階段/失敗原因", "AI內容概要"];
    const rows = appState.records.map(r => [
        r.id, r.scan_time, r.status, r.qr_content || "", r.decode_stage || "", r.ai_summary || ""
    ].map(v => '"' + String(v).replace(/"/g, '""') + '"').join(","));

    const csvContent = "\uFEFF" + [headers.join(","), ...rows].join("\n");
    const blob = new Blob([csvContent], { type: "text/csv;charset=utf-8;" });
    const a = document.createElement("a");
    const ts = new Date().toISOString().slice(0, 19).replace(/[:T]/g, "_");
    a.href = URL.createObjectURL(blob);
    a.download = "qr_report_" + ts + ".csv";
    a.click();
}

function escapeHtml(str) {
    return String(str)
        .replace(/&/g, "&amp;")
        .replace(/</g, "&lt;")
        .replace(/>/g, "&gt;")
        .replace(/"/g, "&quot;");
}

// ==================== 7. 事件綁定與系統初始化 ====================
window.addEventListener("DOMContentLoaded", async () => {
    await db.init();
    await refreshTable();

    document.getElementById("btn-ble-connect").addEventListener("click", connectBLE);
    document.getElementById("search-input").addEventListener("input", refreshTable);
    document.getElementById("filter-status").addEventListener("change", refreshTable);
    document.getElementById("group-mode").addEventListener("change", refreshTable);
    document.getElementById("btn-ai-summary").addEventListener("click", generateAISummary);
    document.getElementById("btn-tts").addEventListener("click", toggleTTS);
    document.getElementById("btn-export-csv").addEventListener("click", exportCSV);

    document.querySelectorAll("th[data-sort]").forEach(th => {
        th.addEventListener("click", () => {
            const col = th.dataset.sort;
            if (appState.sortCol === col) {
                appState.sortDesc = !appState.sortDesc;
            } else {
                appState.sortCol = col;
                appState.sortDesc = true;
            }
            refreshTable();
        });
    });

    document.getElementById("select-all-checkbox").addEventListener("change", (e) => {
        document.querySelectorAll(".row-checkbox").forEach(cb => cb.checked = e.target.checked);
    });

    document.getElementById("btn-delete-selected").addEventListener("click", async () => {
        const checked = Array.from(document.querySelectorAll(".row-checkbox:checked")).map(cb => cb.dataset.id);
        if (checked.length === 0) return alert("請先勾選要刪除的資料列。");
        if (!confirm("確定要刪除已勾選的 " + checked.length + " 筆紀錄嗎？")) return;
        await db.deleteRecords(checked);
        appState.selectedId = null;
        await refreshTable();
    });

    document.getElementById("btn-copy-content").addEventListener("click", () => {
        const rec = appState.records.find(r => String(r.id) === String(appState.selectedId));
        if (!rec || !rec.qr_content) return;
        navigator.clipboard.writeText(rec.qr_content);
        const btn = document.getElementById("btn-copy-content");
        btn.textContent = "✅ 已複製！";
        setTimeout(() => btn.textContent = "📋 複製內容", 1500);
    });

    document.getElementById("btn-download-img").addEventListener("click", () => {
        const rec = appState.records.find(r => String(r.id) === String(appState.selectedId));
        if (!rec || !rec.image_blob) return;
        const a = document.createElement("a");
        a.href = URL.createObjectURL(rec.image_blob);
        a.download = "qr_" + rec.id + "_" + rec.scan_time.replace(/[: ]/g, "_") + ".jpg";
        a.click();
    });

    const modal = document.getElementById("api-modal");
    document.getElementById("btn-api-key").addEventListener("click", () => {
        document.getElementById("input-gemini-key").value = localStorage.getItem("GEMINI_API_KEY") || "";
        modal.classList.remove("hidden");
        modal.classList.add("flex");
    });
    document.getElementById("btn-close-modal").addEventListener("click", () => {
        modal.classList.add("hidden");
        modal.classList.remove("flex");
    });
    document.getElementById("btn-save-key").addEventListener("click", () => {
        localStorage.setItem("GEMINI_API_KEY", document.getElementById("input-gemini-key").value.trim());
        modal.classList.add("hidden");
        modal.classList.remove("flex");
        alert("✅ API Key 已安全儲存於本機瀏覽器！");
    });
});
