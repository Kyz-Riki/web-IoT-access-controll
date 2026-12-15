#ifndef CONFIG_H
#define CONFIG_H

#include "types.h"   // Dibutuhkan oleh REGISTER_READER & modul lainnya

// ============================================
//  TEST-DEV: Konfigurasi untuk Testing
//  Berdasarkan template.ino (Wiegand dengan filter pulsa)
//  + koneksi ke server web (FastAPI)
// ============================================

// ============================================
//  HARDWARE PINS — ESP32-S3
// ============================================

// Reader MASUK (sisi luar pintu)
#define PIN_IN_D0              4     // Data 0 (kabel Hijau) — voltage divider 5V→3.3V
#define PIN_IN_D1              5     // Data 1 (kabel Kuning) — voltage divider 5V→3.3V

// Reader KELUAR (sisi dalam pintu — plug & play, siap dicolok kapan saja tanpa flash ulang)
#define PIN_OUT_D0             16    // Data 0 (kabel Hijau) — voltage divider 5V→3.3V
#define PIN_OUT_D1             17    // Data 1 (kabel Kuning) — voltage divider 5V→3.3V
#define ENABLE_EXIT_READER     true  // true = reader keluar selalu siap (GPIO16/17 INPUT_PULLUP saat kosong)
#define SWAP_READERS           false // true = tukar pin reader IN <-> OUT tanpa bongkar wiring

// Relay — dropbolt lock
#define PIN_RELAY              6     // Relay IN (resistor 1k seri ke IN relay)
#define RELAY_ACTIVE_LOW       true  // true = relay module active LOW

// Push Button exit lama (NO ke GND) — tetap aktif selama belum dicabut (-1 = nonaktif)
// Saat tombol ditekan: buka dropbolt + catat log BUTTON (direction=out)
#define PIN_BTN                15

// Kontak NO break-glass darurat untuk LOG saja (-1 = nonaktif sampai break-glass dipasang di GPIO7)
// Pemutusan power dropbolt dilakukan secara hardware lewat kontak NC break-glass
#define PIN_EMERGENCY_BTN      -1

// LED & Buzzer per reader (opsional, active LOW, set -1 jika tidak pakai)
#define RFID_IN_LED_PIN        -1
#define RFID_IN_BUZZER_PIN     -1
#define RFID_OUT_LED_PIN       -1
#define RFID_OUT_BUZZER_PIN    -1

// Door Sensor (opsional, set -1 jika tidak pakai)
#define DOOR_SENSOR_PIN        -1

// ============================================
//  KONFIGURASI NETWORK — WiFi Only (untuk tes)
// ============================================

#define WIFI_SSID       "VALVINDO"
#define WIFI_PASSWORD   ""
#define WIFI_TIMEOUT_MS 10000

// ============================================
//  KONFIGURASI SERVER
// ============================================

#define SERVER_HOST     "192.168.1.10"   // IP laptop/server
#define SERVER_PORT     8000
#define SERVER_BASE_URL "http://192.168.1.10:8000"

// API Endpoints (sesuai server/routers/esp.py)
#define API_WHITELIST       "/api/esp/whitelist"
#define API_TAP             "/api/esp/tap"
#define API_HEARTBEAT       "/api/esp/heartbeat"
#define API_DOOR_STATUS     "/api/esp/door-status"
#define API_MODE            "/api/esp/mode"
#define API_REGISTER_SCAN   "/api/esp/register-scan"
#define API_PENDING_COMMAND "/api/esp/pending-command"

// ============================================
//  IDENTITAS ESP32
// ============================================

// Kosongkan ("") agar ESP32 otomatis menghasilkan ID unik dari MAC Address bawaan chip (contoh: "esp-a1b2c3").
// Dengan cara ini, beberapa ESP32 bisa menggunakan 1 file kode yang SAMA persis tanpa perlu diedit manual.
// Atau isi manual (misal: "esp-01") jika ingin menentukan ID sendiri.
#define ESP_ID_CUSTOM   ""

// Forward declaration fungsi ID hardware (dari wifi_manager)
const char* wifiGetDeviceId();

#define ESP_ID          wifiGetDeviceId()
#define DOOR_NAME       "Pintu Dev"    // Nama pintu default (bisa diubah dari Web Dashboard)

// ============================================
//  TIMING
// ============================================

#define UNLOCK_MS               6000    // Durasi unlock dropbolt (ms)
#define ANTI_DOUBLE_TAP_MS      1500    // Jeda anti double-tap (ms)
#define HEARTBEAT_INTERVAL_MS   30000   // Kirim heartbeat tiap 30 detik
#define WHITELIST_SYNC_MS       300000  // Sync kartu setiap 5 menit jika offline
#define MODE_CHECK_MS           2000    // Cek mode register tiap 2 detik
#define HTTP_TIMEOUT_MS         3000    // Timeout HTTP request (ms)
#define HTTP_CONNECT_TIMEOUT_MS 1500    // Timeout TCP socket connect (ms)
#define BTN_DEBOUNCE_MS         200     // Debounce push button (ms)

// Wiegand timing (standar Wiegand 40-100 µs; 30 µs tetap membuang spike EMI < 20 µs)
#define WG_TIMEOUT_US   30000   // Timeout antar bit terakhir (µs)
#define WG_MAX_BITS     64      // Maksimal bit yang diterima
#define MIN_PULSE_US    30      // Lebar minimum pulsa valid (µs) — diturunkan dari 150 agar reader 40-100µs responsif
#define MAX_PULSE_US    1500    // Lebar maksimum pulsa valid (µs)
#define IGNORE_MS       800     // Abaikan input setelah relay berpindah

// ============================================
//  ATURAN DUAL READER (MASUK & KELUAR)
// ============================================

// Samakan EXIT_REQUIRE_SCHEDULE dengan server/config.py!
#define EXIT_REQUIRE_SCHEDULE   false // false = keluar tidak cek jadwal
#define EXIT_LOCAL_FIRST        true  // true = reader keluar validasi whitelist lokal dulu (respons instan)

// Registrasi kartu baru hanya lewat reader ini (reader keluar tetap jalan normal)
#define REGISTER_READER         READER_IN

// Dedupe UID sama di reader berbeda untuk mitigasi cross-read (ms)
#define CROSS_READ_DEDUP_MS     2000

// Jam dianggap valid jika epoch UTC > 2023-11-14 (NTP sudah sync)
#define MIN_VALID_EPOCH         1700000000UL

// ============================================
//  NTP
// ============================================

#define NTP_SERVER      "pool.ntp.org"
#define NTP_GMT_OFFSET  25200   // GMT+7 (WIB) = 7 * 3600
#define NTP_DAYLIGHT    0

// ============================================
//  KAPASITAS
// ============================================

#define MAX_CARDS       300     // Maks kartu di whitelist lokal (aman di SRAM & NVS ESP32-S3)
#define MAX_SCHEDULES   40      // Maks schedule rules
#define UID_MAX_LENGTH  12      // Panjang maks string UID

// ============================================
//  SERIAL
// ============================================

#define SERIAL_BAUD     115200

// ============================================
//  FREERTOS & WATCHDOG
// ============================================

#define WDT_TIMEOUT_SEC         15      // Timeout Hardware Watchdog (15 detik — aman untuk dual-core & network)
#define NET_TASK_STACK_SIZE     8192    // Ukuran stack task Core 0 (bytes)
#define TAP_QUEUE_SIZE          64      // Kapasitas antrean tap event offline (2 reader)

// ============================================
//  OTA (Over-The-Air) WIRELESS UPLOAD
// ============================================

#define ENABLE_OTA              true           // Aktifkan upload firmware via WiFi
// Kosongkan ("") agar hostname mDNS otomatis unik mengikuti ESP_ID (misal: esp-a1b2c3.local).
// Aman untuk multi-ESP32 di 1 jaringan tanpa bentrok nama.
#define OTA_HOSTNAME_CUSTOM     ""
#define OTA_PASSWORD            "admin123"     // Password upload (kosongkan jika tanpa password)
#define OTA_PORT                3232           // Port standar ArduinoOTA

// ============================================
//  MODE TESTING
// ============================================

// true  = kartu valid apa saja membuka (tanpa cek server/whitelist)
// false = validasi via server / whitelist lokal
#define ALLOW_ANY_CARD   false

// true  = harus parity OK sebelum diproses
// false = abaikan parity
#define REQUIRE_PARITY   true

// true  = cetak heartbeat Serial tiap 2 detik (debug)
#define DEBUG_HEARTBEAT          false

// true  = uji 2 reader Wiegand lewat Serial saja (tanpa WiFi/server, Fase 3)
#define WIEGAND_SERIAL_TEST_ONLY false

#endif // CONFIG_H
