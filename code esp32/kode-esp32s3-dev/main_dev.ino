#include "types.h"
#include "config.h"
#include "wifi_manager.h"
#include "wiegand_reader.h"
#include "relay_control.h"
#include "access_control.h"
#include "api_client.h"

#if WIEGAND_SERIAL_TEST_ONLY

// ============================================
//  MODE UJI DRIVER DUAL WIEGAND VIA SERIAL (FASE 3)
//  Set WIEGAND_SERIAL_TEST_ONLY true di config.h untuk menguji
//  Reader IN & Reader OUT tanpa WiFi / Server.
// ============================================

static unsigned long _testLastTap[READER_COUNT] = { 0, 0 };
static unsigned long _testLastNoiseReport = 0;

void setup() {
  relayInit();
#ifdef RGB_BUILTIN
  neopixelWrite(RGB_BUILTIN, 0, 0, 0);
#endif
  Serial.begin(SERIAL_BAUD);
  unsigned long t0 = millis();
  while (!Serial && millis() - t0 < 3000) { delay(10); }
  delay(200);

  Serial.println();
  Serial.println("====================================================");
  Serial.println("   TEST DRIVER DUAL WIEGAND (SERIAL ONLY — FASE 3)");
  Serial.println("   Ketik 'r' + Enter : simulasi relay unlock + ignore");
  Serial.println("   Ketik 's' + Enter : status noise & idle per reader");
  Serial.println("====================================================");

  wiegandInit();
  relaySetIgnore(1000);
  wiegandClearAll();
}

void loop() {
  if (!relayIsIgnoring()) {
    wiegandLatchAll();
  }
  relayUpdate();

  while (Serial.available()) {
    char c = Serial.read();
    if (c == 'r' || c == 'R') {
      if (!relayIsIgnoring()) {
        wiegandLatchAll();
      }
      Serial.println("[TEST] 🔓 Simulasi relayUnlockTimed(2000ms) + ignore noise...");
      relayUnlockTimed(2000);
    } else if (c == 's' || c == 'S') {
      for (uint8_t i = 0; i < READER_COUNT; i++) {
        ReaderId r = static_cast<ReaderId>(i);
        Serial.printf("[TEST] Reader %-3s | enabled=%s | idle=%us | rejected=%u\n",
                      readerToStr(r),
                      wiegandIsEnabled(r) ? "YES" : "NO",
                      (unsigned)wiegandGetLastFrameAgeSec(r),
                      (unsigned)wiegandGetRejectedCount(r));
      }
    }
  }

  if (millis() - _testLastNoiseReport >= 5000) {
    _testLastNoiseReport = millis();
    for (uint8_t i = 0; i < READER_COUNT; i++) {
      ReaderId r = static_cast<ReaderId>(i);
      uint32_t rj = wiegandGetRejectedCount(r);
      if (rj > 0) {
        Serial.printf("[Wiegand %s Filter] ℹ️ %u pulsa noise dibuang\n",
                      readerToStr(r), (unsigned)rj);
      }
    }
  }

  if (relayIsIgnoring()) {
    wiegandDiscardRaw();
    return;
  }

  for (uint8_t i = 0; i < READER_COUNT; i++) {
    ReaderId r = static_cast<ReaderId>(i);
    if (!wiegandIsEnabled(r)) continue;

    String uidStr;
    uint8_t bits = 0;
    if (!wiegandTakeCard(r, uidStr, bits)) continue;

    if (millis() - _testLastTap[i] < ANTI_DOUBLE_TAP_MS) {
      wiegandClearPending(r);
      continue;
    }
    _testLastTap[i] = millis();

    Serial.printf("[TEST] 🪪 Reader %-3s (%s) -> UID: %s (%u bit) @ %lums\n",
                  readerToStr(r),
                  dirToStr(r == READER_OUT ? DIR_OUT : DIR_IN),
                  uidStr.c_str(), bits, millis());
  }
}

#else  // !WIEGAND_SERIAL_TEST_ONLY

#if ENABLE_OTA
#include <ArduinoOTA.h>
#endif

#include <time.h>
#include <esp_system.h>
#include <esp_idf_version.h>
#include <esp_task_wdt.h>
#include <freertos/FreeRTOS.h>
#include <freertos/task.h>
#include <freertos/queue.h>

// ============================================
//  FreeRTOS Queue Data Structures
// ============================================

enum EventType : uint8_t {
  EVENT_TAP_LOG,
  EVENT_REGISTER_SCAN
};

struct TapEvent {
  EventType type;
  char      uid[UID_MAX_LENGTH + 1];
  char      status[12];       // "granted" / "denied"
  char      reason[24];       // "unregistered", "blocked", "out_of_schedule", "manual_unlock"
  char      accessLevel[12];  // "admin", "S1", "physical", etc.
  uint8_t   direction;        // Direction (DIR_IN / DIR_OUT)
  uint32_t  tsEpoch;          // Epoch UTC saat tap (0 jika NTP belum valid)
  uint32_t  tapMs;            // millis() saat tap -> hitung age_sec saat kirim
  uint32_t  seq;              // Nomor urut event -> event_id unik
};

static QueueHandle_t xTapQueue      = NULL;
static TaskHandle_t  xNetTaskHandle = NULL;

// ============================================
//  Timing & Dedupe Trackers (Core 1)
// ============================================

static unsigned long lastTapTime[READER_COUNT] = { 0, 0 };
static unsigned long lastNoiseReport           = 0;
static unsigned long lastDebugHb               = 0;

// Dedupe cross-read antar reader (D8)
static char          lastCrossUid[UID_MAX_LENGTH + 1] = { 0 };
static unsigned long lastCrossMs                      = 0;
static uint8_t       lastCrossReader                  = READER_COUNT;

// ID unik per boot & sequence number untuk idempotensi event_id
static char     bootTag[9] = { 0 };
static uint32_t eventSeq   = 0;

// ============================================
//  Shared State (Thread-Safe)
// ============================================

static volatile bool registerMode          = false; // True jika dashboard meminta registrasi kartu
static volatile bool serverAvailable       = false;
static volatile bool remoteUnlockRequested = false; // True jika ada remote unlock dari web
static volatile bool otaInProgress         = false; // True saat Core 0 sedang flashing OTA

// ============================================
//  Forward Declarations
// ============================================

uint32_t nowEpochOrZero();
void enqueueTapLog(const char* uid, const char* status, const char* reason,
                   const char* accessLevel, Direction dir);
void checkPushButton();
void checkEmergencyButton();
void pollReader(ReaderId reader, Direction dir);
void handleCardTap(const char* uid, uint8_t bits, Direction dir, ReaderId reader);
void feedbackGranted(ReaderId reader);
void feedbackDenied(ReaderId reader);
void networkTask(void *pvParameters);
void initWatchdog();
#if ENABLE_OTA
void setupOTA();
#endif

// ============================================
//  SETUP
// ============================================

void setup() {
  // 1. Inisialisasi Relay (Dropbolt) sedini mungkin di milidetik ke-0
  // agar pin tidak mengambang (floating) dan memicu aktivasi liar saat boot
  relayInit();

  // Matikan LED WS2812B onboard ESP32-S3 agar tidak menyilaukan / bentrok pin
#ifdef RGB_BUILTIN
  neopixelWrite(RGB_BUILTIN, 0, 0, 0);
#endif

  // Buat tag acak per boot untuk event_id unik lintas reboot
  snprintf(bootTag, sizeof(bootTag), "%08x", (unsigned)esp_random());

  Serial.begin(SERIAL_BAUD);
  unsigned long t0 = millis();
  while (!Serial && millis() - t0 < 3000) { delay(10); }
  delay(200);

  Serial.println();
  Serial.println("====================================================");
  Serial.println("   ACCESS CONTROL IoT (Dual-RFID IN/OUT) — ESP32-S3");
  Serial.printf("   Device ID   : %s (boot=%s)\n", ESP_ID, bootTag);
  Serial.printf("   Pintu       : %s\n", DOOR_NAME);
  Serial.printf("   Reader OUT  : %s%s\n",
                ENABLE_EXIT_READER ? "Aktif" : "Nonaktif",
                (ENABLE_EXIT_READER && SWAP_READERS) ? " (SWAPPED)" : "");
  Serial.printf("   Exit Rule   : %s | %s\n",
                EXIT_LOCAL_FIRST ? "Local-First" : "Server-First",
                EXIT_REQUIRE_SCHEDULE ? "Wajib Jadwal" : "Bebas Jadwal");
  Serial.printf("   Reg Reader  : Reader %s (Reader OUT selalu normal)\n", readerToStr(REGISTER_READER));
  Serial.printf("   Mode Tes    : %s\n", ALLOW_ANY_CARD ? "Semua Kartu Valid" : "Validasi Server/Whitelist");
  Serial.println("====================================================");

  // 2. Inisialisasi Sensor Pintu
  doorSensorInit();

  // 3. Inisialisasi Push Button Exit lama (tetap jalan berdampingan sampai reader keluar dipasang)
  if (PIN_BTN >= 0) {
    pinMode(PIN_BTN, INPUT_PULLUP);
    Serial.printf("[Setup] ✅ Push Button exit aktif di GPIO%d (buka pintu + log dir=out)\n", PIN_BTN);
  }

  // 3b. Inisialisasi Kontak NO Break-Glass Darurat (untuk LOG saja — buka pintu via NC hardware)
  if (PIN_EMERGENCY_BTN >= 0) {
    pinMode(PIN_EMERGENCY_BTN, INPUT_PULLUP);
    Serial.printf("[Setup] ✅ Monitoring break-glass darurat aktif di GPIO%d (log only)\n", PIN_EMERGENCY_BTN);
  }

  // 4. Inisialisasi Wiegand Reader (Multi-Channel)
  wiegandInit();
  relaySetIgnore(1000); // Abaikan noise awal boot
  wiegandClearAll();

  // 5. Inisialisasi Access Control Whitelist Lokal
  accessControlInit();

  // 6. Inisialisasi WiFi
  wifiInit();

  // 7. Buat FreeRTOS Queue untuk Komunikasi Core 1 -> Core 0
  xTapQueue = xQueueCreate(TAP_QUEUE_SIZE, sizeof(TapEvent));
  if (xTapQueue == NULL) {
    Serial.println("[Setup] ❌ Gagal membuat FreeRTOS xTapQueue!");
  } else {
    Serial.printf("[Setup] ✅ FreeRTOS xTapQueue siap (kapasitas %d, %u byte/slot)\n",
                  TAP_QUEUE_SIZE, (unsigned)sizeof(TapEvent));
  }

  // 8. Jalankan Network Task di Core 0 (Background)
  xTaskCreatePinnedToCore(
    networkTask,
    "NetWorker",
    NET_TASK_STACK_SIZE,
    NULL,
    1,                  // Priority normal (cooperative)
    &xNetTaskHandle,
    0                   // Pin ke Core 0!
  );

  // 9. Inisialisasi Hardware Watchdog Timer (WDT) untuk Core 1
  initWatchdog();

  // Catatan: ArduinoOTA diinisialisasi di networkTask (Core 0) SETELAH WiFi tersambung
  // agar UDP & mDNS terikat dengan benar walaupun WiFi belum siap saat boot.

  Serial.println();
  Serial.println(">> Sistem siap digunakan (Dual-Core + Dual-RFID aktif). Siap tap kartu <<");
  Serial.println("====================================================");
  Serial.println();
}

// ============================================
//  MAIN LOOP (Core 1 — Real-Time I/O)
// ============================================

void loop() {
  // Feed Hardware Watchdog Timer (mencegah auto-reboot)
  esp_task_wdt_reset();

#if ENABLE_OTA
  // Pause aktivitas reader/HTTP di Core 1 selama OTA sedang menulis flash
  if (otaInProgress) {
    if (relayIsUnlocked()) {
      relayLock();
    }
    wiegandDiscardRaw();
    delay(10);
    return;
  }
#endif

  // 0. Amankan frame lengkap ke pending slot SEBELUM relay bisa berpindah
  if (!relayIsIgnoring()) {
    wiegandLatchAll();
  }

  // 1. Auto-lock relay jika durasi unlock sudah habis (safe rollover)
  relayUpdate();

  // 1b. Periksa perintah Remote Unlock dari Web Dashboard
  if (remoteUnlockRequested) {
    remoteUnlockRequested = false;
    Serial.println();
    Serial.println("─────────────────────────────────────────────");
    Serial.println("[Core 1] 🌐 REMOTE UNLOCK diterima dari Web Dashboard");
    if (!relayIsIgnoring()) {
      wiegandLatchAll();
    }
    feedbackGranted(READER_IN);
    relayUnlockTimed(UNLOCK_MS);
    Serial.println("─────────────────────────────────────────────");
  }

  // 2. Polling Push Button exit lama (jika aktif di GPIO15)
  if (PIN_BTN >= 0) {
    checkPushButton();
  }

  // 2b. Monitoring kontak NO break-glass darurat (hanya mencatat log)
  if (PIN_EMERGENCY_BTN >= 0) {
    checkEmergencyButton();
  }

  // 3. Laporan filter noise berkala per reader
  if (millis() - lastNoiseReport >= 5000) {
    lastNoiseReport = millis();
    for (uint8_t i = 0; i < READER_COUNT; i++) {
      ReaderId r = static_cast<ReaderId>(i);
      uint32_t rj = wiegandGetRejectedCount(r);
      if (rj > 0) {
        Serial.printf("[Wiegand %s Filter] ℹ️ %u pulsa noise berhasil dibuang\n",
                      readerToStr(r), (unsigned)rj);
      }
    }
  }

  // 4. Debug Heartbeat Serial
  if (DEBUG_HEARTBEAT && millis() - lastDebugHb >= 2000) {
    lastDebugHb = millis();
    Serial.printf("[Status] Core1 Uptime: %lus | WiFi: %s | Relay: %s | FreeHeap: %u\n",
                  millis() / 1000,
                  wifiIsConnected() ? "Online" : "Offline",
                  relayGetState(),
                  ESP.getFreeHeap());
  }

  // 5. Cek apakah relay sedang dalam periode ignore noise (buang raw ISR, pending aman)
  if (relayIsIgnoring()) {
    wiegandDiscardRaw();
    vTaskDelay(pdMS_TO_TICKS(5));
    return;
  }

  // 6. Polling kedua reader secara bergantian (pending slot aman lintas ignore)
  pollReader(READER_IN, DIR_IN);
  if (ENABLE_EXIT_READER && !relayIsIgnoring()) {
    pollReader(READER_OUT, DIR_OUT);
  }

  // Jeda 5ms agar Core 1 tidak busy-loop 100% (lebih dingin & hemat daya; ISR Wiegand tetap real-time)
  vTaskDelay(pdMS_TO_TICKS(5));
}

// ============================================
//  HELPERS — Waktu, Queue & Polling Reader
// ============================================

uint32_t nowEpochOrZero() {
  time_t t = time(nullptr);
  return (t > (time_t)MIN_VALID_EPOCH) ? (uint32_t)t : 0;
}

void enqueueTapLog(const char* uid, const char* status, const char* reason,
                   const char* accessLevel, Direction dir) {
  TapEvent ev;
  memset(&ev, 0, sizeof(ev));
  ev.type = EVENT_TAP_LOG;
  strncpy(ev.uid, uid ? uid : "", UID_MAX_LENGTH);
  ev.uid[UID_MAX_LENGTH] = '\0';
  strncpy(ev.status, status ? status : "denied", sizeof(ev.status) - 1);
  ev.status[sizeof(ev.status) - 1] = '\0';
  strncpy(ev.reason, reason ? reason : "", sizeof(ev.reason) - 1);
  ev.reason[sizeof(ev.reason) - 1] = '\0';
  strncpy(ev.accessLevel, accessLevel ? accessLevel : "", sizeof(ev.accessLevel) - 1);
  ev.accessLevel[sizeof(ev.accessLevel) - 1] = '\0';
  ev.direction = static_cast<uint8_t>(dir);
  ev.tsEpoch   = nowEpochOrZero();
  ev.tapMs     = millis();
  ev.seq       = ++eventSeq;

  if (xTapQueue) {
    if (xQueueSend(xTapQueue, &ev, 0) != pdTRUE) {
      Serial.println("[Core 1] ⚠️ xTapQueue penuh! Log tap dibuang");
    }
  }
}

void pollReader(ReaderId reader, Direction dir) {
  if (!wiegandIsEnabled(reader)) return;

  String uidStr;
  uint8_t bits = 0;
  if (!wiegandTakeCard(reader, uidStr, bits)) {
    return;
  }

  unsigned long nowMs = millis();

  // 1. Anti double-tap per reader
  if (lastTapTime[reader] != 0 && (nowMs - lastTapTime[reader]) < ANTI_DOUBLE_TAP_MS) {
    wiegandClearPending(reader);
    return;
  }

  // 2. Dedupe cross-read antar reader (D8):
  //    UID yang sama terbaca di reader lain dalam CROSS_READ_DEDUP_MS -> abaikan
  if (lastCrossReader < READER_COUNT &&
      lastCrossReader != static_cast<uint8_t>(reader) &&
      strcasecmp(lastCrossUid, uidStr.c_str()) == 0 &&
      (nowMs - lastCrossMs) < CROSS_READ_DEDUP_MS) {
    Serial.printf("[Core 1] 🛡️ Cross-read dedupe: UID %s di Reader %s diabaikan (%lums setelah Reader %s)\n",
                  uidStr.c_str(), readerToStr(reader),
                  nowMs - lastCrossMs,
                  readerToStr(static_cast<ReaderId>(lastCrossReader)));
    wiegandClearPending(reader);
    return;
  }

  lastTapTime[reader] = nowMs;
  strncpy(lastCrossUid, uidStr.c_str(), UID_MAX_LENGTH);
  lastCrossUid[UID_MAX_LENGTH] = '\0';
  lastCrossMs     = nowMs;
  lastCrossReader = static_cast<uint8_t>(reader);

  handleCardTap(uidStr.c_str(), bits, dir, reader);
}

// ============================================
//  HANDLE TAP (Core 1 — Dual-RFID IN / OUT)
// ============================================

void handleCardTap(const char* uid, uint8_t bits, Direction dir, ReaderId reader) {
  Serial.println();
  Serial.println("─────────────────────────────────────────────");
  Serial.printf("[Core 1] 🪪 Kartu terdeteksi di Reader %s (dir=%s): %s (%u bit)\n",
                readerToStr(reader), dirToStr(dir), uid, bits);

  // Jika mode ALLOW_ANY_CARD aktif (testing)
  if (ALLOW_ANY_CARD) {
    Serial.println("[Core 1] 🔓 [MODE TES] Kartu diterima langsung!");
    if (!relayIsIgnoring()) wiegandLatchAll();
    feedbackGranted(reader);
    relayUnlockTimed(UNLOCK_MS);
    Serial.println("─────────────────────────────────────────────");
    return;
  }

  // Mode Registrasi Kartu Baru — HANYA lewat REGISTER_READER (D5: Reader OUT tetap normal!)
  if (registerMode) {
    if (reader == REGISTER_READER) {
      Serial.printf("[Core 1] 📋 Mode Registrasi aktif (Reader %s) — Antrekan UID ke Core 0...\n",
                    readerToStr(reader));
      feedbackGranted(reader);

      TapEvent ev;
      memset(&ev, 0, sizeof(ev));
      ev.type = EVENT_REGISTER_SCAN;
      strncpy(ev.uid, uid, UID_MAX_LENGTH);
      ev.uid[UID_MAX_LENGTH] = '\0';

      if (xTapQueue) {
        xQueueSend(xTapQueue, &ev, 0);
      }
      Serial.println("─────────────────────────────────────────────");
      return;
    } else {
      Serial.printf("[Core 1] ℹ️ Mode registrasi aktif, tap di Reader %s tetap diproses normal (keselamatan)\n",
                    readerToStr(reader));
    }
  }

  // ══════════════════════════════════════════════
  //  ARAH KELUAR — LOCAL-FIRST (D7: pintu langsung terbuka tanpa tunggu HTTP)
  // ══════════════════════════════════════════════
  if (dir == DIR_OUT && EXIT_LOCAL_FIRST) {
    Serial.println("[Core 1] ⚡ Reader KELUAR (Local-First) — Validasi whitelist lokal...");
    AccessResult localRes;
    char localLvl[12] = {0};
    bool localGranted = accessControlValidate(uid, DIR_OUT, localRes, localLvl, sizeof(localLvl));

    if (localGranted) {
      Serial.printf("[Core 1] ✅ LOCAL EXIT GRANTED (Level: %s) — Pintu dibuka instan!\n", localLvl);
      if (!relayIsIgnoring()) wiegandLatchAll();
      feedbackGranted(reader);
      relayUnlockTimed(UNLOCK_MS);
      enqueueTapLog(uid, "granted", "", localLvl, DIR_OUT);
      Serial.println("─────────────────────────────────────────────");
      Serial.println();
      return;
    }

    // Lokal menolak (bisa jadi kartu aktif milik pintu lain -> kasus D2 no_door_access)
    // Tanyakan ke server jika online; server mengizinkan kartu terdaftar+aktif keluar
    if (serverAvailable && wifiIsConnected()) {
      Serial.println("[Core 1] 🌐 Lokal menolak keluar — Verifikasi ke server (cek kasus D2)...");
      TapResponse resp = apiSendTap(uid, DIR_OUT);

      if (resp.success) {
        if (strcmp(resp.action, "grant") == 0) {
          Serial.printf("[Core 1] ✅ SERVER EXIT GRANTED (Pemegang: %s)\n", resp.cardHolder);
          if (!relayIsIgnoring()) wiegandLatchAll();
          feedbackGranted(reader);
          relayUnlockTimed(UNLOCK_MS);
        } else {
          Serial.printf("[Core 1] ❌ SERVER EXIT DENIED: %s (Pemegang: %s)\n", resp.reason, resp.cardHolder);
          feedbackDenied(reader);
        }
        Serial.println("─────────────────────────────────────────────");
        Serial.println();
        return;
      } else {
        Serial.println("[Core 1] ⚠️ Server tidak merespons, gunakan hasil penolakan lokal.");
        serverAvailable = false;
      }
    }

    // Offline & lokal menolak
    Serial.printf("[Core 1] %s (Level: %s)\n", accessResultToString(localRes), localLvl);
    feedbackDenied(reader);
    enqueueTapLog(uid, "denied", accessResultToReason(localRes), localLvl, DIR_OUT);
    Serial.println("─────────────────────────────────────────────");
    Serial.println();
    return;
  }

  // ══════════════════════════════════════════════
  //  ARAH MASUK (atau KELUAR jika EXIT_LOCAL_FIRST=false)
  //  Online -> Realtime Server, Offline -> Whitelist Lokal
  // ══════════════════════════════════════════════
  if (serverAvailable && wifiIsConnected()) {
    Serial.println("[Core 1] 🌐 ESP32 Online — Mengirim tap ke server untuk validasi realtime...");
    TapResponse resp = apiSendTap(uid, dir);

    if (resp.success) {
      if (strcmp(resp.action, "grant") == 0) {
        Serial.printf("[Core 1] ✅ SERVER GRANTED (Pemegang: %s)\n", resp.cardHolder);
        // Amankan tap reader lain yang mungkin masuk selama menunggu HTTP sebelum relay berpindah
        if (!relayIsIgnoring()) wiegandLatchAll();
        feedbackGranted(reader);
        relayUnlockTimed(UNLOCK_MS);
      } else {
        Serial.printf("[Core 1] ❌ SERVER DENIED: %s (Pemegang: %s)\n", resp.reason, resp.cardHolder);
        feedbackDenied(reader);
      }
      // Server sudah memvalidasi, mencatat log ke DB, dan broadcast ke web secara realtime
      Serial.println("─────────────────────────────────────────────");
      Serial.println();
      return;
    } else {
      Serial.println("[Core 1] ⚠️ Server tidak merespons (HTTP timeout/error), fallback ke validasi lokal...");
      serverAvailable = false;
      // Lanjutkan ke validasi lokal di bawah
    }
  }

  // Validasi lokal terhadap whitelist di RAM (Offline Fallback)
  Serial.println("[Core 1] 📴 Mode Offline — Validasi lokal terhadap whitelist internal RAM...");
  AccessResult result;
  char accessLevel[12] = {0};
  bool granted = accessControlValidate(uid, dir, result, accessLevel, sizeof(accessLevel));

  Serial.printf("[Core 1] %s (Level: %s)\n", accessResultToString(result), accessLevel);

  if (granted) {
    if (!relayIsIgnoring()) wiegandLatchAll();
    feedbackGranted(reader);
    relayUnlockTimed(UNLOCK_MS);
  } else {
    feedbackDenied(reader);
  }

  // Kirim event ke antrean Core 0 untuk dilaporkan ke database server saat koneksi kembali
  enqueueTapLog(uid, granted ? "granted" : "denied", accessResultToReason(result), accessLevel, dir);

  Serial.println("─────────────────────────────────────────────");
  Serial.println();
}

// ============================================
//  PUSH BUTTON EXIT (Core 1 — Transisi / Legacy GPIO15)
// ============================================
// Tetap berfungsi membuka pintu + mencatat log (dir=out) selama push button lama masih terpasang.
// Saat reader KELUAR dipasang di GPIO16/17, push button boleh langsung dicabut (pin tetap HIGH).

void checkPushButton() {
  static bool lastRead  = HIGH;
  static bool stableBtn = HIGH;
  static unsigned long tChange = 0;

  bool r = digitalRead(PIN_BTN);
  if (r != lastRead) {
    lastRead = r;
    tChange  = millis();
  }

  if (millis() - tChange > BTN_DEBOUNCE_MS && r != stableBtn) {
    stableBtn = r;

    if (stableBtn == LOW && !relayIsUnlocked() && !relayIsIgnoring()) {
      Serial.println();
      Serial.println("─────────────────────────────────────────────");
      Serial.printf("[Core 1] 🔘 Push Button (GPIO%d) ditekan — BUKA PINTU MANUAL (dir=out)\n", PIN_BTN);
      if (!relayIsIgnoring()) {
        wiegandLatchAll();
      }
      feedbackGranted(READER_IN);
      relayUnlockTimed(UNLOCK_MS);
      enqueueTapLog("BUTTON", "granted", "manual_unlock", "physical", DIR_OUT);
      Serial.println("─────────────────────────────────────────────");
      Serial.println();
    }
  }
}

// ============================================
//  BREAK-GLASS DARURAT (Core 1 — Log Only)
// ============================================
// Kontak NC break-glass memutus power +12V dropbolt langsung secara hardware.
// Kontak NO ke PIN_EMERGENCY_BTN hanya digunakan untuk mencatat log ke server.

void checkEmergencyButton() {
  static bool lastRead  = HIGH;
  static bool stableBtn = HIGH;
  static unsigned long tChange = 0;

  bool r = digitalRead(PIN_EMERGENCY_BTN);
  if (r != lastRead) {
    lastRead = r;
    tChange  = millis();
  }

  // Debounce stabil (edge HIGH -> LOW mencatat tepat 1 log walau break-glass mengunci)
  if (millis() - tChange > BTN_DEBOUNCE_MS && r != stableBtn) {
    stableBtn = r;

    if (stableBtn == LOW) {
      Serial.println();
      Serial.println("─────────────────────────────────────────────");
      Serial.printf("[Core 1] 🚨 BREAK-GLASS DARURAT aktif (GPIO%d) — Mencatat log manual_unlock (dir=out)\n",
                    PIN_EMERGENCY_BTN);
      enqueueTapLog("BUTTON", "granted", "manual_unlock", "physical", DIR_OUT);
      Serial.println("─────────────────────────────────────────────");
      Serial.println();
    }
  }
}

// ============================================
//  NETWORK TASK (Core 0 — Background Worker)
// ============================================

void networkTask(void *pvParameters) {
  Serial.printf("[Core 0] 🌐 Network Task aktif di Core %d\n", xPortGetCoreID());

  unsigned long lastHeartbeat     = 0;
  unsigned long lastWhitelistSync = 0;
  unsigned long lastModeCheck     = 0;
  bool wasOnline                  = false;
  bool otaStarted                 = false;
  bool lastReportedUnlocked       = (strcmp(doorGetPhysicalState(), "unlocked") == 0);

  // Helper lokal untuk kirim heartbeat lengkap dengan status reader keluar & diagnostik pulsa
  auto sendHeartbeatWithReaders = [](char* verBuf, size_t verLen) -> bool {
    bool exitActive = wiegandIsEnabled(READER_OUT);
    int32_t exitIdle = exitActive ? (int32_t)wiegandGetLastFrameAgeSec(READER_OUT) : -1;
    WiegandDiag dIn  = wiegandPopHeartbeatDiag(READER_IN);
    WiegandDiag dOut = wiegandPopHeartbeatDiag(READER_OUT);
    return apiSendHeartbeat(
      doorGetPhysicalState(), verBuf, verLen,
      exitActive, exitIdle,
      &dIn, exitActive ? &dOut : NULL
    );
  };

  // Coba koneksi awal saat boot
  wifiConnect();
  if (wifiIsConnected()) {
    wasOnline = true;
    serverAvailable = true;
#if ENABLE_OTA
    setupOTA();
    otaStarted = true;
#endif
    char serverWlVer[16] = {0};
    bool hbOk = sendHeartbeatWithReaders(serverWlVer, sizeof(serverWlVer));
    serverAvailable = hbOk;
    if (hbOk) {
      if (accessControlGetVersion()[0] == '\0' || accessControlNeedsSync(serverWlVer)) {
        Serial.println("[Core 0] 📥 Whitelist berubah/belum ada — mengunduh whitelist awal...");
        apiSyncWhitelist();
      } else {
        Serial.printf("[Core 0] ✅ Whitelist lokal sudah sesuai server (ver=%s) — skip unduh\n", serverWlVer);
      }
    }
  }

  // Daftarkan networkTask (Core 0) ke Task Watchdog Timer
  esp_task_wdt_add(NULL);
  Serial.printf("[Core 0] 🛡️ Network Task terdaftar di Watchdog (Core %d)\n", xPortGetCoreID());

  for (;;) {
    // Feed watchdog untuk Core 0 di setiap siklus loop
    esp_task_wdt_reset();

    // 1. Reconnect WiFi secara non-blocking jika terputus
    wifiReconnectIfNeeded();
    bool online = wifiIsConnected();

#if ENABLE_OTA
    // Inisialisasi OTA sekali begitu WiFi pertama kali tersambung
    if (online && !otaStarted) {
      setupOTA();
      otaStarted = true;
    }
#endif

    // 2. Deteksi transisi Offline -> Online (Pemicu Sinkronisasi Instan jika ada perubahan)
    if (!wasOnline && online) {
      Serial.println();
      Serial.println("[Core 0] 🔄 Koneksi server pulih! Mengecek NTP & versi whitelist...");
      wasOnline = true;
      lastHeartbeat = millis();
      lastWhitelistSync = millis();
      if (!ntpIsSynced()) {
        ntpSync();
      }
      char serverWlVer[16] = {0};
      bool hbOk = sendHeartbeatWithReaders(serverWlVer, sizeof(serverWlVer));
      serverAvailable = hbOk;
      if (hbOk && (accessControlGetVersion()[0] == '\0' || accessControlNeedsSync(serverWlVer))) {
        apiSyncWhitelist();
      }
    } else if (wasOnline && !online) {
      wasOnline = false;
      serverAvailable = false;
      Serial.println("[Core 0] ⚠️ Terputus dari server. Log tap offline akan ditahan di antrean.");
    }

    // 2b. Laporkan perubahan status relay/pintu secara real-time (unlocked <-> locked)
    bool currentUnlocked = (strcmp(doorGetPhysicalState(), "unlocked") == 0);
    if (online && currentUnlocked != lastReportedUnlocked) {
      if (apiSendDoorStatus(currentUnlocked ? "unlocked" : "locked")) {
        lastReportedUnlocked = currentUnlocked;
        Serial.printf("[Core 0] 🚪 Status pintu dilaporkan ke server: %s\n",
                      currentUnlocked ? "unlocked" : "locked");
      }
    }

    // 3. Proses antrean TapEvent (Tahan di antrean jika offline / gagal kirim)
    TapEvent ev;
    while (xTapQueue != NULL && xQueuePeek(xTapQueue, &ev, 0) == pdTRUE) {
      if (!online) {
        // Jangan buang antrean saat offline! Biarkan tersimpan untuk di-flush nanti
        break;
      }

      // Feed WDT saat menguras antrean offline panjang (hingga 64 event)
      esp_task_wdt_reset();

      bool success = false;
      if (ev.type == EVENT_REGISTER_SCAN) {
        success = apiSendRegisterScan(ev.uid);
        if (success) {
          registerMode = false;
          Serial.println("[Core 0] ✅ Register scan terkirim ke dashboard web");
        }
      } else if (ev.type == EVENT_TAP_LOG) {
        uint32_t ageSec = (uint32_t)((millis() - ev.tapMs) / 1000UL);
        char eventId[40];
        snprintf(eventId, sizeof(eventId), "%s-%s-%lu", ESP_ID, bootTag, (unsigned long)ev.seq);
        success = apiSendTapLog(
          ev.uid, ev.status, ev.reason, ev.accessLevel,
          static_cast<Direction>(ev.direction),
          ev.tsEpoch, ageSec, eventId
        );
      }

      if (success) {
        // Pop dari antrean HANYA setelah sukses terkirim ke server
        TapEvent popped;
        xQueueReceive(xTapQueue, &popped, 0);
      } else {
        // Server mungkin tidak merespon/down sementara -> hentikan pengurasan antrean
        serverAvailable = false;
        break;
      }
    }

    // 4. Polling Mode Check (Normal / Register Mode)
    if (online && (millis() - lastModeCheck >= MODE_CHECK_MS)) {
      lastModeCheck = millis();
      char modeStr[16] = {0};
      if (apiCheckMode(modeStr, sizeof(modeStr))) {
        if (strcmp(modeStr, "register") == 0 && !registerMode) {
          registerMode = true;
          Serial.println();
          Serial.println("╔═══════════════════════════════════════════╗");
          Serial.println("║  📋 MODE REGISTRASI AKTIF DARI WEB         ║");
          Serial.printf ("║  Tap kartu baru di Reader %-3s...           ║\n", readerToStr(REGISTER_READER));
          Serial.println("║  (Reader KELUAR tetap berfungsi normal)    ║");
          Serial.println("╚═══════════════════════════════════════════╝");
        } else if (strcmp(modeStr, "normal") == 0 && registerMode) {
          registerMode = false;
          Serial.println("[Core 0] ↩️ Kembali ke mode normal (Access Control)");
        }
      }

      // Cek antrean perintah tertunda dari dashboard (misal Remote Unlock)
      char cmdStr[16] = {0};
      if (apiCheckPendingCommand(cmdStr, sizeof(cmdStr))) {
        if (strcmp(cmdStr, "unlock") == 0) {
          Serial.println("[Core 0] 🔓 Menerima perintah Remote Unlock dari web dashboard!");
          remoteUnlockRequested = true;
        }
      }
    }

    // 5. Kirim Heartbeat ke Server berkala + cek apakah versi whitelist berubah
    if (online && (millis() - lastHeartbeat >= HEARTBEAT_INTERVAL_MS)) {
      lastHeartbeat = millis();
      char serverWlVer[16] = {0};
      bool ok = sendHeartbeatWithReaders(serverWlVer, sizeof(serverWlVer));
      serverAvailable = ok;

      // Unduh whitelist HANYA jika ada perubahan data di server (hemat RAM/jaringan/NVS Flash)
      if (ok && (accessControlGetVersion()[0] == '\0' || accessControlNeedsSync(serverWlVer))) {
        Serial.printf("[Core 0] 🔔 Perubahan whitelist terdeteksi (lokal=%s -> server=%s), menyinkronkan...\n",
                      accessControlGetVersion()[0] ? accessControlGetVersion() : "-",
                      serverWlVer[0] ? serverWlVer : "-");
        apiSyncWhitelist();
        lastWhitelistSync = millis();
      }
    }

    // 6. Fallback sync berkala HANYA jika belum punya versi (misal server versi lama)
    if (online && accessControlGetVersion()[0] == '\0' && (millis() - lastWhitelistSync >= WHITELIST_SYNC_MS)) {
      lastWhitelistSync = millis();
      apiSyncWhitelist();
    }

    // 7. Handle OTA (Wireless Upload) jika terhubung ke WiFi & OTA sudah siap
#if ENABLE_OTA
    if (online && otaStarted) {
      ArduinoOTA.handle();
    }
#endif

    // Beri jeda 40ms agar CPU Core 0 tidak 100% dan task FreeRTOS lain tetap jalan
    vTaskDelay(pdMS_TO_TICKS(40));
  }
}

// ============================================
//  HARDWARE WATCHDOG TIMER (WDT)
// ============================================

void initWatchdog() {
#if defined(ESP_IDF_VERSION) && (ESP_IDF_VERSION >= ESP_IDF_VERSION_VAL(5, 0, 0))
  // Arduino-ESP32 3.x (ESP-IDF 5.x):
  // TWDT biasanya sudah di-init otomatis oleh Arduino core saat boot.
  // Gunakan esp_task_wdt_reconfigure agar tidak terjadi error ESP_ERR_INVALID_STATE.
  esp_task_wdt_config_t twdt_config = {
    .timeout_ms = WDT_TIMEOUT_SEC * 1000,
    .idle_core_mask = 0,
    .trigger_panic = true,
  };
  esp_err_t err = esp_task_wdt_reconfigure(&twdt_config);
  if (err == ESP_ERR_INVALID_STATE) {
    // Jika belum diinisialisasi oleh framework, lakukan init
    esp_task_wdt_init(&twdt_config);
  }
  esp_task_wdt_add(NULL); // Daftarkan loopTask (Core 1)
#else
  // Arduino-ESP32 2.x (ESP-IDF 4.x)
  esp_task_wdt_init(WDT_TIMEOUT_SEC, true);
  esp_task_wdt_add(NULL); // Daftarkan loopTask (Core 1)
#endif
  Serial.printf("[WDT] ✅ Hardware Watchdog aktif (%d detik timeout, memantau Core 1 & Core 0)\n", WDT_TIMEOUT_SEC);
}

// ============================================
//  OTA (Over-The-Air) WIRELESS UPLOAD
// ============================================

#if ENABLE_OTA
void setupOTA() {
  const char* otaHost = (strlen(OTA_HOSTNAME_CUSTOM) > 0) ? OTA_HOSTNAME_CUSTOM : ESP_ID;

  ArduinoOTA.setPort(OTA_PORT);
  ArduinoOTA.setHostname(otaHost);
  if (strlen(OTA_PASSWORD) > 0) {
    ArduinoOTA.setPassword(OTA_PASSWORD);
  }

  ArduinoOTA.onStart([]() {
    otaInProgress = true; // Minta Core 1 mengunci relay & berhenti baca reader/HTTP
    delay(25);            // Beri kesempatan Core 1 mengunci pintu sebelum flash ditulis
    Serial.println("[OTA] 🚀 Menerima pembaruan firmware nirkabel...");
  });

  ArduinoOTA.onEnd([]() {
    Serial.println("\n[OTA] ✅ Update sukses! ESP32 akan me-reboot...");
  });

  ArduinoOTA.onProgress([](unsigned int progress, unsigned int total) {
    esp_task_wdt_reset(); // Feed watchdog Core 0 agar tidak memotong proses flashing
    unsigned int pct = (total > 0) ? (progress * 100U / total) : 0;
    Serial.printf("[OTA] Flashing: %u%%\r", pct);
  });

  ArduinoOTA.onError([](ota_error_t error) {
    otaInProgress = false; // Kembalikan operasi normal Core 1 jika OTA gagal
    Serial.printf("[OTA] ❌ Error[%u]: ", error);
    if (error == OTA_AUTH_ERROR) Serial.println("Auth Failed (Password salah)");
    else if (error == OTA_BEGIN_ERROR) Serial.println("Begin Failed");
    else if (error == OTA_CONNECT_ERROR) Serial.println("Connect Failed");
    else if (error == OTA_RECEIVE_ERROR) Serial.println("Receive Failed");
    else if (error == OTA_END_ERROR) Serial.println("End Failed");
  });

  ArduinoOTA.begin();
  Serial.printf("[OTA] ✅ Siap menerima upload wireless (mDNS: %s.local | IP: %s | Port %d)\n",
                otaHost, wifiGetIP().c_str(), OTA_PORT);
}
#endif

// ============================================
//  FEEDBACK AUDIO / VISUAL (Per Reader)
// ============================================

static void _getFeedbackPins(ReaderId reader, int8_t &ledPin, int8_t &buzPin) {
  bool useOut = (reader == READER_OUT);
  if (SWAP_READERS && ENABLE_EXIT_READER) {
    useOut = !useOut;
  }
  ledPin = useOut ? RFID_OUT_LED_PIN : RFID_IN_LED_PIN;
  buzPin = useOut ? RFID_OUT_BUZZER_PIN : RFID_IN_BUZZER_PIN;
}

void feedbackGranted(ReaderId reader) {
  int8_t ledPin = -1, buzPin = -1;
  _getFeedbackPins(reader, ledPin, buzPin);

  if (ledPin >= 0) {
    digitalWrite(ledPin, LOW); // LED ON
  }
  if (buzPin >= 0) {
    digitalWrite(buzPin, LOW);
    delay(150);
    digitalWrite(buzPin, HIGH);
  }
  if (ledPin >= 0) {
    delay(200);
    digitalWrite(ledPin, HIGH); // LED OFF
  }
}

void feedbackDenied(ReaderId reader) {
  int8_t ledPin = -1, buzPin = -1;
  _getFeedbackPins(reader, ledPin, buzPin);

  if (buzPin >= 0) {
    for (int i = 0; i < 3; i++) {
      digitalWrite(buzPin, LOW);
      delay(80);
      digitalWrite(buzPin, HIGH);
      delay(80);
    }
  }
}

#endif // WIEGAND_SERIAL_TEST_ONLY
