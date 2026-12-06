#include <Arduino.h>
#include <NimBLEDevice.h>
#include <ArduinoJson.h>    
#include "mbedtls/base64.h" 
#include "rom/tjpgd.h" 
#include "esp_heap_caps.h"
#include "driver/uart.h"    

// ===== 藍牙 BLE UUID 設定 =====
#define SERVICE_UUID   "6E400001-B5A3-F393-E0A9-E50E24DCCA9E"
#define CHAR_UUID_RX   "6E400002-B5A3-F393-E0A9-E50E24DCCA9E" // 接收手機指令
#define CHAR_UUID_TX   "6E400003-B5A3-F393-E0A9-E50E24DCCA9E" // 發送解碼文字
#define CHAR_UUID_IMG  "6E400004-B5A3-F393-E0A9-E50E24DCCA9E" // 發送裁剪圖片

HardwareSerial visionAISerial(1);
#define VISION_AI_TX 43
#define VISION_AI_RX 44

NimBLECharacteristic* pTxChar = nullptr;
NimBLECharacteristic* pImgChar = nullptr;
bool deviceConnected = false;
bool sending = false;

// ===== FreeRTOS 訊號量 =====
SemaphoreHandle_t imageBufferSemaphore = NULL; 

// ===== 全置於 PSRAM 的大快取區 =====
#define PARSE_BUF_SIZE (640 * 480)
char* rxStreamBuffer = nullptr;
uint8_t* decodedJpegBuffer = nullptr;
uint8_t* croppedCanvasBuffer = nullptr;       // 存放智慧裁剪出的二維碼局部畫布
size_t globalImageSize = 0;
volatile bool isDataReadyForTask = false;

size_t rxWriteIndex = 0;
unsigned long lastReceiveTime = 0, lastTime = 0;
bool isCollecting = false;
volatile size_t currentChunkSize = 20; // 預設 BLE 單包有效負載為 20 bytes

volatile bool chunkAckReceived = false;

struct CropBox {
  int x; int y; int w; int h;
  bool isValid = false;
};
volatile CropBox currentQRCodeBox;

struct SpiRamAllocator : ArduinoJson::Allocator {
  void* allocate(size_t size) override { return heap_caps_malloc(size, MALLOC_CAP_SPIRAM); }
  void deallocate(void* pointer) override { heap_caps_free(pointer); }
  void* ptr_reallocate(void* ptr, size_t new_size) { return heap_caps_realloc(ptr, new_size, MALLOC_CAP_SPIRAM); }
};

class ServerCallbacks : public NimBLEServerCallbacks {

  void onConnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo) override {
    deviceConnected = true;
    Serial.println("➔ [藍牙] 裝置已連線");
    pServer->updateConnParams(connInfo.getConnHandle(), 6, 12, 0, 400);
  }

  void onMTUChange(uint16_t MTU, NimBLEConnInfo& connInfo) override {
    currentChunkSize = (MTU > 23) ? (MTU - 3) : 20; 
    Serial.printf("➔ [藍牙] MTU 更新為: %d, 單包上限: %d\n", MTU, MTU - 3);
  }

  void onDisconnect(NimBLEServer* pServer, NimBLEConnInfo& connInfo, int reason) override {
    deviceConnected = false;
    currentChunkSize = 20; // 重設單包上限
    Serial.printf("➔ [藍牙] 裝置已斷線 (原因: %d)，重新廣播中...\n", reason);
    NimBLEDevice::startAdvertising();
  }
};

class RxCallbacks : public NimBLECharacteristicCallbacks {
  // 5. 2.x 的 onWrite 必須加上 NimBLEConnInfo& connInfo 才能正確 override
  void onWrite(NimBLECharacteristic* pChar, NimBLEConnInfo& connInfo) override {
    // 6. getValue() 回傳 NimBLEAttValue，可直接轉為 std::string 或直接用 data()/length()
    NimBLEAttValue val = pChar->getValue();
    size_t dataLen = val.length();
    if (dataLen == 0) return;

    const uint8_t* rawData = val.data();
    std::string_view packet(reinterpret_cast<const char*>(rawData), dataLen);

    if (packet == "ACK") {
      chunkAckReceived = true;
      return;
    }

    if (packet.rfind("AT+", 0) != 0) {
      if (packet.find("CMD+QR:OK") != std::string::npos) {
        sending = false;
        lastTime = millis() + 5000 - 100;
      }
      if (packet.find("CMD+QR:FAIL") != std::string::npos) {
        sending = false;
      }
      return;
    }

    visionAISerial.write(rawData, dataLen);
    uint8_t lastByte = rawData[dataLen - 1];
    if (lastByte != '\n' && lastByte != '\r') {
      visionAISerial.print("\r\n"); 
    }
  }
};

struct CropDecoderContext {
  const uint8_t* jpegData; size_t jpegSize; size_t readOffset; uint8_t* outBuffer; int fullWidth; int fullHeight; CropBox cropTarget;
};

static UINT tjpgd_crop_input_func(JDEC* decoder, BYTE* buf, UINT len) {
  CropDecoderContext* ctx = (CropDecoderContext*)decoder->device;
  if (ctx->readOffset + len > ctx->jpegSize) len = ctx->jpegSize - ctx->readOffset;
  if (len > 0 && buf) memcpy(buf, ctx->jpegData + ctx->readOffset, len);
  ctx->readOffset += len;
  return len;
}

static UINT tjpgd_crop_output_func(JDEC* decoder, void* bitmap, JRECT* rect) {
  CropDecoderContext* ctx = (CropDecoderContext*)decoder->device;
  uint8_t* rgb = (uint8_t*)bitmap;
  int rect_width = rect->right - rect->left + 1;
  int rect_height = rect->bottom - rect->top + 1;
  for (int y = 0; y < rect_height; y++) {
    int global_y = rect->top + y;
    if (global_y < ctx->cropTarget.y || global_y >= (ctx->cropTarget.y + ctx->cropTarget.h)) continue;
    for (int x = 0; x < rect_width; x++) {
      int global_x = rect->left + x;
      if (global_x < ctx->cropTarget.x || global_x >= (ctx->cropTarget.x + ctx->cropTarget.w)) continue;
      int local_x = global_x - ctx->cropTarget.x;
      int local_y = global_y - ctx->cropTarget.y;
      uint8_t r = rgb[(y * rect_width + x) * 3 + 0];
      uint8_t g = rgb[(y * rect_width + x) * 3 + 1];
      uint8_t b = rgb[(y * rect_width + x) * 3 + 2];
      ctx->outBuffer[local_y * ctx->cropTarget.w + local_x] = (r * 38 + g * 75 + b * 15) >> 7;
    }
  }
  return 1;
}

// ============================================================================
// 手動注入 ESP32 影像格式定義，免安裝相機驅動庫
// ============================================================================
typedef enum {
    PIXFORMAT_RGB565,    // 2BPP/RGB565
    PIXFORMAT_YUV422,    // 2BPP/YUV422
    PIXFORMAT_YUV420,    // 1.5BPP/YUV420
    PIXFORMAT_GRAYSCALE, // 1BPP/GRAYSCALE
    PIXFORMAT_JPEG,      // JPEG/COMPRESSED
    PIXFORMAT_RGB888,    // 3BPP/RGB888
    PIXFORMAT_RAW,       // RAW
    PIXFORMAT_RGB444,    // 3BPP/RGB444
    PIXFORMAT_RGB555,    // 3BPP/RGB555
} pixformat_t;

extern "C" {
  bool fmt2jpg(const uint8_t *src, size_t src_len, uint16_t width, uint16_t height, pixformat_t format, uint8_t quality, uint8_t **out, size_t *out_len);
}

void processQRCode(const uint8_t* jpegData, size_t jpegSize, CropBox box) {
  if (jpegData == NULL || jpegSize == 0 || !box.isValid) return;

  JDEC decoder; 
  size_t workBufferSize = 6144; 
  void* workBuffer = heap_caps_malloc(workBufferSize, MALLOC_CAP_INTERNAL | MALLOC_CAP_8BIT);
  if (workBuffer == NULL) {
    sending = false;
    return;
  }

  CropDecoderContext ctx = { jpegData, jpegSize, 0, croppedCanvasBuffer, 0, 0, box };
  if (jd_prepare(&decoder, tjpgd_crop_input_func, workBuffer, workBufferSize, &ctx) != JDR_OK) {
    heap_caps_free(workBuffer); 
    sending = false;
    return;
  }
  
  ctx.fullWidth = decoder.width; 
  ctx.fullHeight = decoder.height;
  if (ctx.cropTarget.x + ctx.cropTarget.w > ctx.fullWidth) ctx.cropTarget.w = ctx.fullWidth - ctx.cropTarget.x;
  if (ctx.cropTarget.y + ctx.cropTarget.h > ctx.fullHeight) ctx.cropTarget.h = ctx.fullHeight - ctx.cropTarget.y;

  memset(croppedCanvasBuffer, 255, ctx.cropTarget.w * ctx.cropTarget.h);
  if (jd_decomp(&decoder, tjpgd_crop_output_func, 0) != JDR_OK) { 
    heap_caps_free(workBuffer); 
    sending = false;
    return; 
  }
  heap_caps_free(workBuffer);

  int cw = ctx.cropTarget.w; 
  int ch = ctx.cropTarget.h;

  uint8_t* outJpgBuf = nullptr; 
  size_t outJpgLen = 0;
  bool success = fmt2jpg(croppedCanvasBuffer, cw * ch, cw, ch, PIXFORMAT_GRAYSCALE, 90, &outJpgBuf, &outJpgLen);
  
  if (success && outJpgBuf != nullptr && outJpgLen > 0) {
    if (deviceConnected && pImgChar != nullptr) {
      size_t offset = 0; 
      size_t chunkSize = currentChunkSize; // 使用動態協商的 MTU 大小
      int packetCounter = 0;
      
      uint8_t bleHeader[6];
      bleHeader[0] = 0xAA; bleHeader[1] = 0xBB;
      bleHeader[2] = (outJpgLen >> 24) & 0xFF; bleHeader[3] = (outJpgLen >> 16) & 0xFF;
      bleHeader[4] = (outJpgLen >> 8)  & 0xFF; bleHeader[5] = outJpgLen & 0xFF;
      
      pImgChar->setValue(bleHeader, 6); 
      pImgChar->notify();
      delay(15);

      while (offset < outJpgLen && deviceConnected) {
        size_t takeLen = (outJpgLen - offset > chunkSize) ? chunkSize : (outJpgLen - offset);
        
        bool needAck = ((packetCounter + 1) % 4 == 0) || (offset + takeLen >= outJpgLen);
        if (needAck) {
          chunkAckReceived = false;
        }

        pImgChar->setValue(outJpgBuf + offset, takeLen);
        pImgChar->notify(); // 1.4.3 版為 void 回傳，直接發送
        
        offset += takeLen;
        packetCounter++;

        if (needAck) {
          unsigned long waitStart = millis();
          while (!chunkAckReceived && deviceConnected && (millis() - waitStart < 150)) {
            delay(2);
          }
          if (!chunkAckReceived) {
            Serial.println("⚠️ 單批 ACK 逾時，強制繼續傳送下一批");
          }
        } else {
          delay(5); // 縮小同批次內的封包間隔以提升速度
        }
      }

      if (deviceConnected && offset == outJpgLen) {
        uint8_t bleTail[2] = {0xCC, 0xDD};
        pImgChar->setValue(bleTail, 2); 
        pImgChar->notify();
        delay(15);
      }
    }
  }

  if (outJpgBuf != nullptr) {
    free(outJpgBuf);
  }
}

void ImageProcessorTask(void *pvParameters) {
  char* cleanB64Buffer = (char*)heap_caps_malloc(PARSE_BUF_SIZE, MALLOC_CAP_SPIRAM);
  
  while (1) {
    if (xSemaphoreTake(imageBufferSemaphore, portMAX_DELAY) == pdTRUE) {
      if (cleanB64Buffer == nullptr) {
        isDataReadyForTask = false;
        continue;
      }

      CropBox localBox;
      localBox.isValid = false;
      
      // 精準搜尋小寫複數的 "\"boxes\"" 特徵字
      char* boxesFind = strstr(rxStreamBuffer, "\"boxes\"");
      if (boxesFind != nullptr) {
        // 尋找陣列開頭，相容 [[ 巢狀括號
        char* pBox = strchr(boxesFind, '[');
        while (pBox != nullptr && (*pBox == '[' || *pBox == ' ' || *pBox == '\t')) {
          pBox++;
        }
        
        if (pBox != nullptr) {
          int cx = 0, cy = 0, tw = 0, th = 0, score = 0, tid = 0;
          if (sscanf(pBox, "%d,%d,%d,%d,%d,%d", &cx, &cy, &tw, &th, &score, &tid) >= 4) {
            
            const int PADDING = 15; 

            int target_x = cx - (tw / 2) - PADDING;
            int target_y = cy - (th / 2) - PADDING;
            int target_w = tw + (PADDING * 2);
            int target_h = th + (PADDING * 2);

            // 二進位位元組對齊機制
            // 強制讓寬度與高度轉換為 4 的倍數，防止 fmt2jpg 壓縮時發生跨距錯位(Stride Mismatch)
            target_w = (target_w + 3) & ~3; 
            target_h = (target_h + 3) & ~3;

            // 同步確保起始點座標為偶數
            target_x = target_x & ~1;
            target_y = target_y & ~1;

            // 🛡️ 安全邊界防禦限制
            if (target_x < 0) target_x = 0;
            if (target_y < 0) target_y = 0;
            if (target_x + target_w > 640) target_w = (640 - target_x) & ~3;
            if (target_y + target_h > 480) target_h = (480 - target_y) & ~3;

            // 將完美對齊後的座標寫入暫存器
            localBox.x = target_x;
            localBox.y = target_y;
            localBox.w = target_w;
            localBox.h = target_h;
            
            if (localBox.w > 20 && localBox.h > 20) {
              localBox.isValid = true;
            }
          }
        }
      }

      // 搜尋 JSON 中的 "image" 欄位特徵
      char* b64Find = strstr(rxStreamBuffer, "\"image\"");
      if (b64Find == nullptr) b64Find = strstr(rxStreamBuffer, "\"Image\"");

      if (b64Find != nullptr) {
        char* b64Start = b64Find + 7; 
        while (*b64Start == ':' || *b64Start == '"' || *b64Start == '\\' || *b64Start == ' ') {
          b64Start++;
        }
        
        size_t cleanLen = 0;
        char* p = b64Start;
        
        while (*p != '\0') {
          char c = *p;
          if (c == '"' || c == '}' || c == ',') break;
          
          if (c == '\\' && *(p + 1) == '/') {
            if (cleanLen < (PARSE_BUF_SIZE - 1)) {
              cleanB64Buffer[cleanLen++] = '/'; 
            }
            p += 2; 
            continue;
          }
          
          if (c == ' ') c = '+'; 
          
          if ((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') || 
              (c >= '0' && c <= '9') || c == '+' || c == '/' || c == '=') {
            if (cleanLen < (PARSE_BUF_SIZE - 10)) {
              cleanB64Buffer[cleanLen++] = c;
            }
          }
          p++;
        }
        cleanB64Buffer[cleanLen] = '\0';

        if (cleanLen > 10 && cleanB64Buffer[0] == '9' && cleanB64Buffer[1] == 'j') {
          memmove(cleanB64Buffer + 1, cleanB64Buffer, cleanLen + 1);
          cleanB64Buffer[0] = '/'; 
          cleanLen++;
        }

        while ((cleanLen % 4) != 0) {
          cleanB64Buffer[cleanLen++] = '=';
        }
        cleanB64Buffer[cleanLen] = '\0'; 

        // 執行二進位還原與解碼投遞
        if (cleanLen > 500) { 
          size_t expectedOlen = 0;
          int ret = mbedtls_base64_decode(
            decodedJpegBuffer,        
            PARSE_BUF_SIZE,           
            &expectedOlen,            
            (const unsigned char*)cleanB64Buffer, 
            cleanLen
          );
          
          if (ret == 0 && expectedOlen > 4) {
            if (decodedJpegBuffer[0] == 0xFF && decodedJpegBuffer[1] == 0xD8) {
              globalImageSize = expectedOlen;
              
              // 備用防護：若始終沒抓到有效 boxes，採取全圖傳輸模式
              if (!localBox.isValid) {
                localBox.x = 0; localBox.y = 0;
                localBox.w = 480; localBox.h = 480;
                localBox.isValid = true;
              }
              
              Serial.printf("[Crop_Active:%dx%d]\n", localBox.w, localBox.h);
              
              processQRCode(decodedJpegBuffer, globalImageSize, localBox);
            } else {
              size_t validOffset = 0;
              bool foundJpeg = false;
              for (size_t i = 0; i < expectedOlen - 1; i++) {
                if (decodedJpegBuffer[i] == 0xFF && decodedJpegBuffer[i+1] == 0xD8) {
                  validOffset = i; foundJpeg = true; break;
                }
              }
              if (foundJpeg) {
                if (!localBox.isValid) {
                  localBox.x = 0; localBox.y = 0; localBox.w = 480; localBox.h = 480; localBox.isValid = true;
                }
                processQRCode(decodedJpegBuffer + validOffset, expectedOlen - validOffset, localBox);
              }
            }
          }
        }
      }
      isDataReadyForTask = false; 
    }
  }
}
void setup() {
  Serial.begin(115200); 
  delay(1000); 

  Serial.println("\n===============================================");
  Serial.printf("系統剩餘內部記憶體: %lu Bytes\n", (unsigned long)ESP.getFreeHeap());
  Serial.printf("PSRAM 狀態: %s | 剩餘空間: %lu Bytes\n", psramFound() ? "啟用" : "失敗", (unsigned long)ESP.getFreePsram());
  Serial.println("===============================================\n");
  
  // 開啟連接 Grove 模組的高速硬體序列埠
  visionAISerial.begin(921600, SERIAL_8N1, VISION_AI_RX, VISION_AI_TX);
  visionAISerial.setRxBufferSize(131072); // 128KB 緩衝防止高波特率掉包
  visionAISerial.setTimeout(0);          
  uart_set_rx_full_threshold((uart_port_t)1, 1); 

  Serial.setRxBufferSize(2048);
  Serial.setTxBufferSize(4096); 
  
  while(visionAISerial.available()) visionAISerial.read();

  rxStreamBuffer = (char*)heap_caps_malloc(PARSE_BUF_SIZE, MALLOC_CAP_SPIRAM);
  decodedJpegBuffer = (uint8_t*)heap_caps_malloc(PARSE_BUF_SIZE, MALLOC_CAP_SPIRAM);
  croppedCanvasBuffer = (uint8_t*)heap_caps_malloc(PARSE_BUF_SIZE, MALLOC_CAP_SPIRAM);
  
  if (rxStreamBuffer == nullptr || decodedJpegBuffer == nullptr || croppedCanvasBuffer == nullptr) {
    Serial.println("PSRAM 記憶體分配失敗！"); while(1) delay(1000);
  }

  imageBufferSemaphore = xSemaphoreCreateBinary();

  // 藍牙低功耗 BLE 雙通道服務建置
  NimBLEDevice::init("XIAO-ESP32-S3");
  NimBLEDevice::setMTU(512);
  NimBLEServer* pServer = NimBLEDevice::createServer();
  pServer->setCallbacks(new ServerCallbacks());
  NimBLEService* pService = pServer->createService(SERVICE_UUID);

  pTxChar = pService->createCharacteristic(CHAR_UUID_TX, NIMBLE_PROPERTY::NOTIFY); //文字通道
  pImgChar = pService->createCharacteristic(CHAR_UUID_IMG, NIMBLE_PROPERTY::NOTIFY); //圖片通道啟用
  
  NimBLECharacteristic* pRxChar = pService->createCharacteristic(CHAR_UUID_RX, NIMBLE_PROPERTY::WRITE | NIMBLE_PROPERTY::WRITE_NR);
  pRxChar->setCallbacks(new RxCallbacks());

  // pService->start(); // 2.x 版可省略此行，pServer->start() 會自動啟動所有服務

  NimBLEAdvertising* pAdvertising = NimBLEDevice::getAdvertising();
  
  // 設定主廣播封包（放入服務 UUID 與 Flags）
  NimBLEAdvertisementData advData;
  advData.setFlags(BLE_HS_ADV_F_DISC_GEN | BLE_HS_ADV_F_BREDR_UNSUP);
  advData.setCompleteServices(NimBLEUUID(SERVICE_UUID));
  pAdvertising->setAdvertisementData(advData);

  // 設定掃描回應封包（放入裝置名稱，避免超過 31 bytes 上限）
  NimBLEAdvertisementData scanRespData;
  scanRespData.setName("XIAO-ESP32-S3");
  pAdvertising->setScanResponseData(scanRespData);

  // 啟動 Server 並開始無限期廣播
  pServer->start();
  pAdvertising->start();
  Serial.println("藍牙廣播已啟動，等待連線...");

  do {
    visionAISerial.print("AT+STAT?\r\n");
    delay(10);
  } while (!visionAISerial.find("{\"type\": 0, \"name\": \"STAT?\", \"code\": 0, \"data\": {\"boot_count\": 0, \"is_ready\": 1}}"));
  visionAISerial.print("AT+SENSOR=1,1,2\r\n");
  visionAISerial.print("AT+TSCORE=80\r\n");
  visionAISerial.print("AT+TIOU=50\r\n");
  Serial.println("Grove Vision AI V2 AI就緒！");
  
  xTaskCreatePinnedToCore(ImageProcessorTask, "ImageProcessorTask", 65536, NULL, 1, NULL, 1);

  Serial.println("系統就緒！");
  lastTime = millis();
}

void loop() {
  int availableBytes = visionAISerial.available();
  if (availableBytes > 0) {
    // 只有當背景任務「閒置」時才接收資料，避免覆寫正在解析的緩衝區
    if (!isDataReadyForTask) {
      if (rxWriteIndex + availableBytes < (PARSE_BUF_SIZE - 5)) {
        visionAISerial.readBytes(&rxStreamBuffer[rxWriteIndex], availableBytes);
        rxWriteIndex += availableBytes; 
        lastReceiveTime = micros(); 
        isCollecting = true;
      } else { 
        rxWriteIndex = 0; 
        isCollecting = false; 
      }
    } else {
      // 背景正在處理影像，清空多餘的序列埠資料防止塞車
      while(visionAISerial.available()) visionAISerial.read();
    }
  }

  if (isDataReadyForTask) {
    lastTime = millis();
  } else if (sending){
    if (millis() - lastTime > 10000)sending = false;
  } else if (millis() - lastTime > 100) {
    sending = true;
    visionAISerial.print("AT+INVOKE=1,1,0\r\n");
    lastTime = millis();
  }

  // 5 毫秒超時斷幀機制
  if (isCollecting && (micros() - lastReceiveTime > 5000)) {
    rxStreamBuffer[rxWriteIndex] = '\0'; 
    if (!isDataReadyForTask) {
      isDataReadyForTask = true;
      xSemaphoreGive(imageBufferSemaphore);
    }
    rxWriteIndex = 0; 
    isCollecting = false;
  }

  delay(1); // 餵狗並釋放 CPU 資源
}
