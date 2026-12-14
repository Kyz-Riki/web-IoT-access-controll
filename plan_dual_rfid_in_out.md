# 📋 PLANNING UPDATE: Ganti Push Button → 2 RFID Reader (Log Masuk & Keluar)

> **Target firmware:** `code esp32/kode-esp32s3-dev/` (ESP32-S3, Wiegand, dual-core FreeRTOS)
> **Target server:** `server/` (FastAPI + SQLite + dashboard Alpine.js)
> **Tanggal:** 2026-12-07 — **Revisi 1:** 2026-12-10 (hasil review terhadap kode aktual)

> [!NOTE]
> **Ringkasan revisi 1:**
> - Registrasi kartu hanya lewat reader MASUK; reader KELUAR selalu berfungsi normal (D5)
> - Driver Wiegand pakai *pending slot* agar tap tidak hilang saat flush/ignore relay (§5.2)
> - Tipe `Direction` dipindah ke header bersama (`types.h`)
> - Reader KELUAR *local-first* (D7) dan dedupe cross-read antar reader (D8)
> - Timestamp offline lewat `tapped_at` **+ cadangan `age_sec`**, konversi WIB, idempotensi `event_id`
> - Kolom `received_at` + parameter `after_id` agar sync Odoo tidak kehilangan log offline
> - Default `direction` dari firmware lama ditentukan server (`BUTTON` → `out`)
> - Perbaikan `recent_logs`, purge filter, dan T12 (fail-safe)

---

## 1. Ringkasan Kondisi Sekarang (Hasil Analisis)

| Komponen | Kondisi saat ini | Dampak ke update |
|---|---|---|
| **Reader RFID** | 1 reader Wiegand di `GPIO4 (D0)` / `GPIO5 (D1)` — [wiegand_reader.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/wiegand_reader.cpp) memakai **variabel global static + ISR yang hard-coded ke `PIN_D0/PIN_D1`** | Harus di-refactor jadi **multi-channel** (2 reader, 4 ISR) |
| **Flush buffer Wiegand** | `wiegandFlush()` dipanggil setelah tiap tap ([main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L215-L217)) dan terus-menerus selama ignore 800 ms setelah relay berpindah ([relay_control.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/relay_control.cpp#L47-L53)) | ⚠️ Dengan 2 reader, tap di reader lain **akan terhapus** → perlu *pending slot* per reader (§5.2) |
| **Validasi online blocking** | `apiSendTap()` di Core 1 bisa blocking ±4,5 s (connect 1,5 s + timeout 3 s) | Tap reader lain tertunda; reader KELUAR sebaiknya *local-first* (D7) |
| **Push Button exit** | `GPIO15`, polling + debounce di `checkPushButton()` → log `uid="BUTTON"`, `reason="manual_unlock"` ([main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L327-L375)) | Diganti reader **KELUAR**; GPIO15 dipakai ulang untuk reader |
| **Mode registrasi** | Saat `registerMode`, tap hanya beep **tanpa membuka relay** ([main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L239-L256)); `_register_mode` server **global untuk semua ESP** ([esp.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/esp.py#L40)) | ⚠️ Jika reader KELUAR ikut mode registrasi → orang **terkunci di dalam** selama form registrasi terbuka |
| **Event queue** | `TapEvent {type, uid, status, reason, accessLevel}` — **tidak ada info arah / waktu**, hanya di RAM (32 slot) | Tambah `direction`, `tsEpoch`, `tapMs`, `seq`; antrean hilang saat listrik padam (risiko, §11) |
| **Validasi online** | Core 1 kirim `POST /api/esp/tap` → server validasi per pintu + jadwal | Server perlu tahu arah untuk aturan keluar |
| **Validasi offline** | Whitelist di RAM/NVS, cek terdaftar → aktif → admin → jadwal ([access_control.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/access_control.cpp#L374-L421)). Whitelist hanya berisi kartu **aktif** yang punya akses pintu ini | Tambah parameter arah (keluar skip jadwal). Kartu diblokir offline tercatat `unregistered` |
| **Jam ESP32** | NTP hanya disinkronkan saat WiFi tersambung ([wifi_manager.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/wifi_manager.cpp)); tidak ada RTC | Boot tanpa WiFi → jam tidak valid → perlu cadangan `age_sec` |
| **Relay** | Relay OFF = **terkunci** ([relayInit](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/relay_control.cpp#L20-L23)) | ESP32 mati/hang ≠ pintu terbuka → jalur darurat hardware wajib (§7) |
| **DB `access_logs`** | Kolom: uid, card_holder, division, access_level, status, denied_reason, door_name, door_id, timestamp — **tidak ada kolom arah** ([database.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/database.py#L54-L65)) | Migrasi tambah `direction`, `received_at`, `event_id` |
| **Penyimpanan waktu** | String WIB `%Y-%m-%d %H:%M:%S` dari `now_local()` saat log **diterima** ([database.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/database.py#L13-L15)) | ⚠️ Log offline jamnya salah → pakai waktu tap + konversi UTC→WIB |
| **Retry log offline** | ESP kirim ulang jika respons timeout ([main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L464-L476)) — server bisa sudah INSERT | Log dobel → perlu `event_id` unik |
| **Logs API / CSV** | Mengenali tombol lewat `uid == "BUTTON"` ([logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py#L90-L93)); urut `timestamp DESC` | Tambah field + filter `direction`, `after_id`, kolom CSV "Arah" |
| **Dashboard** | `index.html` live feed dari `recent_logs` ([main.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/main.py#L150-L169)) + WebSocket; `logs.html` kolom Waktu / Identitas / Pintu / Status | Tambah badge **MASUK / KELUAR** + filter arah |
| **Odoo (rencana)** | [PANDUAN_ODOO_SYNC_LOG.md](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/PANDUAN_ODOO_SYNC_LOG.md#L400-L405) — paging `timestamp DESC`, berhenti di `id <= last_synced_id`; check_in/out ditebak dari tap pertama/terakhir | ⚠️ Log offline yang di-backdate akan **terlewat** → wajib `after_id` (urut `id ASC`) |

---

## 2. Konsep Baru

```mermaid
flowchart LR
    subgraph LUAR["Sisi Luar Pintu"]
        RIN["Reader MASUK (Wiegand)"]
    end
    subgraph DALAM["Sisi Dalam Pintu"]
        ROUT["Reader KELUAR (Wiegand)"]
        EBTN["Break-glass darurat (2 kontak)"]
    end
    RIN -->|"GPIO4 / GPIO5"| ESP["ESP32-S3"]
    ROUT -->|"GPIO16 / GPIO17"| ESP
    EBTN -->|"NO ke GPIO7 (opsional log)"| ESP
    EBTN -->|"NC seri power lock"| LOCK["Dropbolt fail-safe"]
    ESP -->|"GPIO6"| RELAY["Relay"] --> LOCK
    ESP -->|"POST /api/esp/tap + direction + tapped_at + event_id"| SRV["FastAPI Server"]
    SRV --> DB[("access_logs: direction, timestamp, received_at, event_id")]
    SRV -->|"WebSocket"| WEB["Dashboard (badge MASUK / KELUAR)"]
    DB -->|"GET /api/logs?after_id="| ODOO["Odoo Sync"]
```

- 1 ESP32 = 1 pintu = **2 reader** (masuk & keluar). Relay tetap satu.
- Setiap tap membawa `direction`: `"in"` atau `"out"`.
- Log remote unlock & log lama (selain `BUTTON`): `direction = NULL` (tampil "-").
- `timestamp` = **waktu tap sebenarnya**, `received_at` = waktu server menerima.

---

## 3. Keputusan Desain (perlu konfirmasi)

| # | Pertanyaan | Rekomendasi default |
|---|---|---|
| D1 | **Aturan reader KELUAR**: perlu cek jadwal juga? | **Tidak.** Kartu terdaftar + aktif → boleh keluar kapan saja (supaya orang tidak terkunci saat lewat jam jadwal). Tidak terdaftar / diblokir → ditolak. Konfigurable: `EXIT_REQUIRE_SCHEDULE false` (firmware) & `EXIT_REQUIRE_SCHEDULE = False` (server) — **nilai keduanya harus sama** |
| D2 | Kartu yang **tidak punya akses pintu ini** (`no_door_access`) boleh keluar? | **Boleh** (online). Offline: hanya kartu di whitelist lokal pintu tsb (lihat §5.4) |
| D3 | Push button dibuang total? | **Diganti break-glass darurat** yang memutus power lock secara hardware + kontak kedua ke GPIO untuk log (§7). Push button exit biasa tidak dipakai lagi |
| D4 | Anti-passback? | **Belum** di fase ini — cukup dicatat |
| D5 | Registrasi kartu baru pakai reader yang mana? | **Hanya reader MASUK** (`REGISTER_READER READER_IN`). Reader KELUAR **selalu** validasi & membuka pintu, termasuk saat mode registrasi aktif (keselamatan — mode registrasi berlaku global ke semua ESP) |
| D6 | Pin reader KELUAR | `GPIO16 (D0)` & `GPIO17 (D1)` — agar push button lama di `GPIO15` tetap bisa berjalan *plug & play* tanpa flash ulang sebelum reader keluar dipasang. Hindari GPIO 0/3/45/46 (strapping), 19/20 (USB), 26–37 (flash/PSRAM), 38/48 (RGB LED). Break-glass log: `GPIO7` (default `-1` sampai dipasang) |
| D7 | Validasi reader KELUAR online atau lokal? | **Local-first.** Cek whitelist lokal dulu → jika granted, **langsung buka** lalu kirim log async. Server hanya ditanya jika lokal menolak (untuk kasus D2). Orang di dalam tidak menunggu HTTP sampai 4,5 s |
| D8 | Cross-read (kartu terbaca kedua reader) | Selain jarak fisik, **dedupe software**: UID sama terbaca di reader lain dalam `CROSS_READ_DEDUP_MS` (2000 ms) → diabaikan |
| D9 | Waktu log offline | `tapped_at` (epoch NTP) jika jam valid; jika tidak, `age_sec` (umur event dari `millis()`) → server hitung `now - age_sec` |

---

## 4. Perubahan Hardware

### 4.1 Wiring Reader KELUAR (sama persis dengan reader MASUK)

| Kabel Reader | Ke |
|---|---|
| VCC (Merah) | +12V DC (PSU yang sama, pastikan arus cukup untuk 2 reader + dropbolt) |
| GND (Hitam) | GND bersama (common ground dengan ESP32) |
| D0 (Hijau) | R 1kΩ seri → **GPIO16** → R 2kΩ ke GND (voltage divider 5V→3.3V) |
| D1 (Kuning) | R 1kΩ seri → **GPIO17** → R 2kΩ ke GND |
| LED / Buzzer (opsional) | GPIO terpisah per reader, atau dibiarkan (reader auto-beep) |

### 4.2 Wiring Break-glass Darurat (pengganti push button)

| Kontak break-glass | Ke |
|---|---|
| **NC** (normally closed) | **Seri dengan +12V ke dropbolt** — ditekan/dipecah → power lock putus → pintu terbuka tanpa ESP32 |
| **NO** (normally open) | `GPIO7` ↔ GND (`INPUT_PULLUP`) — hanya untuk **mencatat log**, bukan untuk membuka |

- Dropbolt wajib tipe **fail-safe** (power-to-lock: terbuka saat tanpa listrik), dihubungkan lewat kontak relay yang sesuai sehingga **relay OFF = lock bertenaga = terkunci** (sesuai logika firmware sekarang).
- Opsional: input dari fire alarm panel juga memutus power lock.

### 4.3 Catatan Pemasangan

> [!WARNING]
> **Jangan pasang 2 reader persis membelakangi** di dinding yang sama. Medan RF bisa tembus dinding tipis/kaca → kartu di depan reader luar ikut terbaca reader dalam (log arah salah). Geser posisi **≥ 30 cm** atau beri pelat logam di belakang reader. Dedupe software (D8) hanya lapisan kedua.

- Gunakan kabel **shielded / twisted pair** untuk D0/D1, terutama yang panjang (> 5 m).
- Hitung ulang kebutuhan arus PSU 12V (2 reader ≈ 2 × 100–150 mA + dropbolt).

---

## 5. Perubahan Firmware (`kode-esp32s3-dev`)

### 5.1 `types.h` (BARU) — tipe bersama

> Wajib di header terpisah: `access_control.h`, `wiegand_reader.h`, dan `main_dev.ino` semuanya memakai tipe ini. Jika didefinisikan di `.ino`, header lain tidak bisa melihatnya dan auto-prototype Arduino untuk tipe custom sering gagal compile.

```cpp
#pragma once
#include <stdint.h>

enum ReaderId  : uint8_t { READER_IN = 0, READER_OUT = 1, READER_COUNT = 2 };
enum Direction : uint8_t { DIR_IN = 0, DIR_OUT = 1 };

inline const char* dirToStr(Direction d) { return d == DIR_OUT ? "out" : "in"; }
```

### 5.2 `config.h`
```cpp
#include "types.h"   // dibutuhkan REGISTER_READER

// Reader MASUK (sisi luar)
#define PIN_IN_D0        4
#define PIN_IN_D1        5
// Reader KELUAR (sisi dalam — plug & play di GPIO16/17)
#define PIN_OUT_D0       16
#define PIN_OUT_D1       17
#define ENABLE_EXIT_READER     true
#define SWAP_READERS           false  // true jika kabel reader terbalik (tanpa bongkar wiring)

// Push button exit lama tetap aktif di GPIO15 selama masa transisi (-1 = nonaktif)
#define PIN_BTN           15

// Kontak NO break-glass untuk LOG saja (-1 = nonaktif sampai dipasang di GPIO7)
#define PIN_EMERGENCY_BTN -1

// Aturan keluar
#define EXIT_REQUIRE_SCHEDULE  false  // false = keluar tidak cek jadwal (samakan dengan server)
#define EXIT_LOCAL_FIRST       true   // reader keluar cek whitelist lokal dulu (D7)

// Registrasi kartu hanya lewat reader ini (D5)
#define REGISTER_READER        READER_IN

// Dedupe UID yang sama di reader berbeda (D8)
#define CROSS_READ_DEDUP_MS    2000

// Jam dianggap valid jika epoch > 2023-11-14 (NTP sudah sync)
#define MIN_VALID_EPOCH        1700000000UL

// Antrean offline (2 reader → lebih cepat penuh) — UBAH define yang sudah ada, jangan duplikat
#define TAP_QUEUE_SIZE         64     // sebelumnya 32

// Feedback per reader (opsional)
#define RFID_IN_LED_PIN      -1
#define RFID_IN_BUZZER_PIN   -1
#define RFID_OUT_LED_PIN     -1
#define RFID_OUT_BUZZER_PIN  -1
```
- Hapus `PIN_D0`, `PIN_D1`, `PIN_BTN`, `RFID_LED_PIN`, `RFID_BUZZER_PIN` lama (atau jadikan alias sementara) agar tidak ada kode yang diam-diam masih memakai pin lama.

### 5.3 `wiegand_reader.h/.cpp` — Refactor Multi-Channel + Pending Slot

**Struct per channel:**
```cpp
struct WiegandChannel {
  uint8_t  pinD0, pinD1;
  volatile uint64_t data;
  volatile uint8_t  bits;
  volatile uint32_t lastUs, fall0, fall1, rejected;
  portMUX_TYPE mux;           // init: portMUX_INITIALIZE(&ch.mux) di wiegandInit()
  // Pending slot: frame lengkap yang sudah "diamankan" dari buffer ISR
  bool     pendingReady;
  uint64_t pendingData;
  uint8_t  pendingBits;
  uint32_t lastFrameMs;       // untuk monitoring kesehatan reader
};
static WiegandChannel _ch[READER_COUNT];
```

**ISR:**
- Gunakan `attachInterruptArg(pin, _isrD0, &_ch[i], CHANGE)` dan `_isrD1`, dengan helper `IRAM_ATTR _handleEdge(WiegandChannel*, bool bitValue)`. Hasilnya cukup 2 fungsi ISR untuk semua channel. Alternatif: 4 ISR tipis.
- Logika filter pulsa/overlap **sama persis** dengan versi sekarang (150–1500 µs, tolak overlap D0/D1).
- Ganti `digitalRead()` di ISR → `gpio_get_level()` (aman di IRAM).
- `SWAP_READERS` ditangani saat inisialisasi (tukar pin channel 0 ↔ 1).

**Konsep pending slot (mencegah tap hilang):**

```mermaid
flowchart LR
    ISR["Buffer ISR per channel"] -->|"wiegandLatchAll(): frame selesai (gap > WG_TIMEOUT_US)"| PEND["Pending slot per channel"]
    ISR -->|"wiegandDiscardRaw(): saat ignore relay"| TRASH["Dibuang (noise relay)"]
    PEND -->|"wiegandTakeCard(r)"| MAIN["loop() → handleCardTap()"]
```

- `wiegandLatchAll()`: untuk tiap channel, jika `bits > 0` dan `micros() - lastUs > WG_TIMEOUT_US` → pindahkan frame ke pending slot (jika slot kosong) dan kosongkan buffer ISR.
- `wiegandDiscardRaw()`: hanya mengosongkan **buffer ISR** (bit parsial/noise), **tidak** menyentuh pending slot.
- Saat relay berpindah, noise relay hanya mengotori buffer ISR. Frame yang sudah selesai sebelumnya (misal tap reader KELUAR saat Core 1 menunggu HTTP) sudah aman di pending slot.

**API baru:**
```cpp
void     wiegandInit();                                         // init semua reader aktif
void     wiegandLatchAll();                                     // amankan frame lengkap ke pending slot
bool     wiegandTakeCard(ReaderId r, String &uid, uint8_t &bits); // ambil & parse pending slot
void     wiegandDiscardRaw();                                   // buang buffer ISR (noise), pending aman
void     wiegandClearPending(ReaderId r);                       // buang pending (anti double-tap)
uint32_t wiegandGetRejectedCount(ReaderId r);
uint32_t wiegandGetLastFrameAgeSec(ReaderId r);                 // kesehatan reader (heartbeat)
```
- Parsing W26/W34 + parity dipindah ke satu fungsi bersama `_parseFrame(data, bits, uidOut)` (tidak diduplikasi).
- Log Serial menyertakan label reader: `[Wiegand IN]` / `[Wiegand OUT]`.

### 5.4 `main_dev.ino`

1. `#include "types.h"`.
2. **`TapEvent`** (≈ 80 byte × 64 slot ≈ 5 KB, aman):
   ```cpp
   struct TapEvent {
     EventType type;
     char     uid[UID_MAX_LENGTH + 1];
     char     status[12];
     char     reason[24];
     char     accessLevel[12];
     uint8_t  direction;   // Direction
     uint32_t tsEpoch;     // epoch UTC saat tap, 0 jika jam belum valid
     uint32_t tapMs;       // millis() saat tap → age_sec saat dikirim
     uint32_t seq;         // nomor urut event (untuk event_id)
   };
   ```
   - `static uint32_t bootId = esp_random();` dan `static uint32_t eventSeq = 0;` → `event_id = "<ESP_ID>-<bootId hex>-<seq>"`.
   - Helper: `uint32_t nowEpochOrZero() { time_t t = time(nullptr); return t > MIN_VALID_EPOCH ? t : 0; }`.
3. **`loop()`** (urutan penting):
   ```cpp
   esp_task_wdt_reset();
   wiegandLatchAll();          // 1. amankan frame lengkap SEBELUM relay bisa berpindah
   relayUpdate();              // 2. auto-lock (bisa memicu ignore)
   // ... remote unlock, emergency button, laporan noise ...
   if (relayIsIgnoring()) {    // 3. buang noise relay saja, pending tetap aman
     wiegandDiscardRaw();
     return;
   }
   pollReader(READER_IN,  DIR_IN);
   if (ENABLE_EXIT_READER) pollReader(READER_OUT, DIR_OUT);
   ```
   - `pollReader()` → `wiegandTakeCard(r, ...)` → cek anti double-tap **per reader** (`lastTapTime[2]`) → cek dedupe cross-read (D8: simpan `lastUid` + `lastUidMs` + `lastUidReader`; UID sama dari reader **lain** < `CROSS_READ_DEDUP_MS` → abaikan) → `handleCardTap(uid, bits, dir, reader)`.
   - **Hapus** `wiegandFlush()` global setelah tap.
4. **`handleCardTap(uid, bits, dir, reader)`**:
   - **Mode registrasi** → hanya jika `reader == REGISTER_READER`. Tap di reader lain tetap diproses normal (D5).
   - **Arah KELUAR + `EXIT_LOCAL_FIRST`** (D7):
     1. `accessControlValidate(uid, DIR_OUT, ...)` → jika granted: buka relay, queue `TapEvent` (log async), selesai.
     2. Jika lokal menolak **dan** online → `apiSendTap(uid, DIR_OUT)` (server bisa grant kartu `no_door_access`, D2).
     3. Jika offline → tolak + queue log.
   - **Arah MASUK** → online `apiSendTap(uid, DIR_IN)`, fallback offline seperti sekarang.
   - Sebelum `relayUnlockTimed()` setelah HTTP blocking, panggil `wiegandLatchAll()` lagi agar tap yang masuk selama menunggu server tidak terbuang oleh ignore.
   - Feedback LED/buzzer ke reader yang di-tap (`feedbackGranted(reader)` / `feedbackDenied(reader)`).
5. **Push button lama dihapus.** Diganti `checkEmergencyButton()` (jika `PIN_EMERGENCY_BTN >= 0`):
   - Hanya **mencatat** log (pintu sudah terbuka secara hardware lewat kontak NC). Log tetap dicatat walaupun relay sedang unlocked.
   - Log: `uid="BUTTON"`, `reason="manual_unlock"`, `accessLevel="physical"`, `direction=DIR_OUT` — kompatibel dengan label yang sudah ada di server/CSV.
6. **Network task (Core 0)**: kirim `apiSendTapLog(ev)` dengan `direction`, `tapped_at` (jika `tsEpoch > 0`), `age_sec = (millis() - ev.tapMs) / 1000`, `event_id`.
7. Update banner Serial & README (pin, alur baru, wiring break-glass).

### 5.5 `access_control.h/.cpp`
- `#include "types.h"`.
- Signature baru: `accessControlValidate(const char* uid, Direction dir, AccessResult&, char* lvl, size_t)`. Overload `String` ikut disesuaikan.
- Jika `dir == DIR_OUT && !EXIT_REQUIRE_SCHEDULE` → setelah cek **terdaftar + aktif**, langsung `GRANTED` (skip jadwal).
- Catatan: whitelist lokal hanya berisi kartu **aktif** yang punya akses ke pintu ini. Jadi saat **offline**, kartu `no_door_access` ditolak di reader keluar. Ini diterima untuk fase ini (ada jalur darurat §7). Opsional fase lanjut: flag `exit_only` di payload whitelist.

### 5.6 `api_client.h/.cpp`
- `apiSendTap(uid, Direction dir)` → body JSON tambah `"direction": "in"|"out"`.
- `apiSendTapLog(const TapEvent& ev)` → tambah `"direction"`, `"tapped_at"` (hanya jika > 0), `"age_sec"`, `"event_id"`.
- Naikkan `body[256]` / `StaticJsonDocument<256>` → **384** (field bertambah + `event_id` ±32 karakter).
- (Opsional) `apiSendHeartbeat` tambah `"exit_reader": true` dan `"reader_out_idle_s"` (dari `wiegandGetLastFrameAgeSec`), lihat §6.7.

---

## 6. Perubahan Server (`server/`)

### 6.1 Database — [database.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/database.py)
Ikuti pola migrasi `try/except` yang sudah ada:
```sql
ALTER TABLE access_logs ADD COLUMN direction TEXT;     -- 'in' | 'out' | NULL
ALTER TABLE access_logs ADD COLUMN received_at DATETIME; -- waktu server menerima (WIB)
ALTER TABLE access_logs ADD COLUMN event_id TEXT;      -- idempotensi log offline
CREATE UNIQUE INDEX IF NOT EXISTS idx_access_logs_event_id
    ON access_logs(event_id) WHERE event_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS idx_access_logs_dir_ts
    ON access_logs(direction, timestamp);              -- komposit (direction saja kardinalitasnya rendah)
```
- Backfill: `UPDATE access_logs SET direction='out' WHERE direction IS NULL AND (UPPER(uid)='BUTTON' OR LOWER(denied_reason)='manual_unlock')`.
- Backfill: `UPDATE access_logs SET received_at = timestamp WHERE received_at IS NULL`.
- Tambahkan kolom baru juga ke `CREATE TABLE access_logs` untuk instalasi baru.

### 6.2 Models — [models.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/models.py)
- `EspTapRequest`:
  ```python
  direction: Optional[str] = None   # None = firmware lama → ditentukan server (§6.3)
  tapped_at: Optional[int] = None   # epoch UTC saat tap (validated_locally)
  age_sec:   Optional[int] = None   # umur event (cadangan jika jam ESP belum valid)
  event_id:  Optional[str] = None   # idempotensi retry
  ```
- `AccessLogResponse`: tambah `direction: Optional[str] = None`, `received_at: Optional[str] = None`.
- `LogPurgeRequest`: tambah `direction: Optional[str] = None`.
- `DashboardStats`: tambah `entries_today: int = 0`, `exits_today: int = 0`.

### 6.3 ESP Router — [esp.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/esp.py)

1. **Resolusi `direction`** (helper `_resolve_direction(tap)`):
   - `"in"` / `"out"` (case-insensitive) → pakai apa adanya.
   - Kosong/tidak dikenal + `uid == "BUTTON"` atau `reason == "manual_unlock"` → `"out"` (firmware lama dengan push button).
   - Kosong/tidak dikenal + kartu → `"in"` (firmware lama, reader tunggal = masuk).
2. **Resolusi waktu** (helper `_resolve_timestamp(tap)`, hanya untuk `validated_locally`):
   ```python
   now = datetime.now(WIB)
   if tap.tapped_at and tap.tapped_at > 1_700_000_000:
       ts = datetime.fromtimestamp(tap.tapped_at, WIB)        # epoch UTC → WIB
   elif tap.age_sec is not None and 0 <= tap.age_sec <= 7 * 86400:
       ts = now - timedelta(seconds=tap.age_sec)
   else:
       ts = now
   # Validasi rentang: tidak > now + 5 menit, tidak < now - 7 hari → fallback now
   return ts.strftime("%Y-%m-%d %H:%M:%S")
   ```
3. **Idempotensi**: jika `event_id` sudah ada di `access_logs` → langsung balas sukses (200) tanpa INSERT & tanpa broadcast. Tangkap juga `IntegrityError` dari unique index (race).
4. **Validasi online arah keluar** (`direction == "out"`, `validated_locally == False`):
   - Tidak terdaftar → `deny / unregistered`
   - Diblokir → `deny / blocked`
   - Selain itu → `grant` (skip `no_door_access` & jadwal, sesuai D1/D2). Jika `config.EXIT_REQUIRE_SCHEDULE = True` → cek jadwal seperti arah masuk.
5. Arah masuk → logika existing tidak berubah.
6. **Perbaikan alasan log offline**: di cabang `validated_locally`, jika reason `unregistered` tapi kartu ada di DB dengan `is_active = 0` → ubah jadi `blocked` (whitelist ESP tidak memuat kartu nonaktif).
7. `_save_log(...)` dan `_broadcast_tap(...)` tambah parameter **keyword dengan default**: `direction=None, timestamp=None, event_id=None`. Ada 16 pemanggilan positional, jadi jangan menyisipkan parameter di tengah. `_save_log` mengisi `received_at = now_local()` dan `timestamp = timestamp or now_local()`.
8. `_broadcast_tap` payload tambah `direction`, `timestamp` (waktu tap), `received_at`, dan `late: true` jika selisih > 60 s (log offline yang baru terkirim).
9. Label `"BUTTON"` tetap didukung (log lama + break-glass).

### 6.4 Logs Router — [logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py)
- `_apply_log_filters` tambah parameter `direction` (`in` / `out` / `none` untuk NULL).
- `list_logs`, `count_logs`, `export_logs_csv`, purge → teruskan `direction`; response menyertakan `direction` & `received_at`.
- **`after_id`** (opsional) di `list_logs`: jika diisi → `WHERE id > ? ORDER BY id ASC`. Ini wajib untuk sync Odoo, karena log offline yang di-backdate punya `id` besar tapi `timestamp` lama.
- `_build_purge_where` → `has_any_filter` **ikut menghitung `req.direction`** (kalau tidak, filter "Arah" saja ditolak 400).
- CSV tambah kolom **"Arah"** (`Masuk` / `Keluar` / `-`) dan **"Diterima Server"** (`received_at`) di **akhir** baris agar urutan kolom lama tidak bergeser.

### 6.5 Doors Router — [doors.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/doors.py#L379-L381)
- Insert log remote unlock: tambahkan `received_at = ts` (kolom baru); `direction` dibiarkan NULL.

### 6.6 Dashboard — [main.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/main.py#L112-L169)
- **Wajib:** `recent_logs` tambah field `direction` (live feed `index.html` diisi dari sini saat halaman dimuat).
- `entries_today` & `exits_today` (granted per arah) di `/api/dashboard/stats`.

### 6.7 (Opsional) Kesehatan Reader via Heartbeat
- `EspHeartbeatRequest`: `exit_reader: Optional[bool] = None`, `reader_out_idle_s: Optional[int] = None`.
- Kolom `doors`: `exit_reader INTEGER`, `reader_out_idle_s INTEGER` (migrasi `try/except`).
- Dipakai di `doors.html` untuk menampilkan "2 reader aktif" dan peringatan jika reader keluar lama tidak mengirim frame.

---

## 7. Safety — WAJIB Diperhatikan

> [!CAUTION]
> Mengganti push button dengan RFID berarti **orang di dalam bergantung pada ESP32 + reader + kartu untuk keluar**. Relay OFF = terkunci, jadi jika **ESP32 mati/hang tetapi PSU 12V lock masih hidup, pintu tetap TERKUNCI**. Reader rusak atau orang lupa kartu juga membuat orang **terkunci di dalam** (berbahaya saat kebakaran).

Rekomendasi minimal:
1. **Break-glass darurat dengan kontak NC seri ke power dropbolt** (hardware, tidak lewat ESP32). Dropbolt harus tipe **fail-safe** (terbuka saat tanpa listrik). Lihat §4.2.
2. Kontak NO break-glass ke `GPIO7` agar tetap tercatat di log (`manual_unlock`, `direction='out'`).
3. Reader KELUAR **tidak pernah** ikut mode registrasi (D5) dan memakai validasi lokal lebih dulu (D7).
4. Watchdog yang sudah ada (15 s) tetap dipertahankan.
5. Koordinasikan dengan regulasi K3/pemadam setempat untuk pintu jalur evakuasi.

---

## 8. Perubahan Dashboard (Frontend)

| Halaman | Perubahan |
|---|---|
| [logs.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/logs.html) | Kolom/badge **Arah** (🟢 `MASUK` ↘ / 🟠 `KELUAR` ↗ / `-`), dropdown filter **Arah**, ikut ke Export CSV & Bersihkan Log (mode filter). Tooltip "diterima server: …" jika `received_at` beda jauh dari `timestamp` |
| [index.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/index.html) | Badge arah di live feed (dari `recent_logs` + WebSocket `direction`). Event `late: true` disisipkan sesuai urutan `timestamp`, bukan selalu di paling atas. `:key` pakai `id`/`event_id`, bukan `timestamp + uid`. Kartu statistik Masuk/Keluar hari ini |
| [doors.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/doors.html) | (Opsional, §6.7) info "2 reader aktif" + peringatan reader keluar idle |

---

## 9. Urutan Pengerjaan (Fase)

| Fase | Pekerjaan | Output |
|---|---|---|
| **1. Server (backward-compatible)** | Migrasi `direction` / `received_at` / `event_id`, update models, `esp.py` (resolusi arah, aturan keluar, waktu tap, idempotensi), `logs.py` (filter, `after_id`, CSV, purge), `main.py` (`recent_logs`, stats), `doors.py` | Server siap terima field baru; ESP lama tetap jalan (kartu → `in`, BUTTON → `out`) |
| **2. Dashboard** | Badge & filter arah di `logs.html` + `index.html` | Log masuk/keluar terlihat |
| **3. Firmware — driver** | `types.h`, refactor `wiegand_reader` multi-channel + pending slot, uji 2 reader via Serial saja | Kedua reader terbaca terpisah, tidak ada tap hilang saat relay berpindah |
| **4. Firmware — logika** | `main_dev.ino` (poll 2 reader, dedupe, register hanya reader IN, exit local-first, emergency log), `access_control`, `api_client` (direction, tapped_at, age_sec, event_id) | Tap in/out tercatat ke server dengan jam benar |
| **5. Hardware** | Pasang reader keluar + break-glass 2 kontak + verifikasi dropbolt fail-safe | Instalasi fisik siap |
| **6. Testing & Dokumentasi** | Skenario §10, update README firmware, `SKEMA_PROJECT.md`, `ARSITEKTUR_SISTEM.md`, `PANDUAN_ODOO_SYNC_LOG.md` (sync pakai `after_id`; check_in = `in` granted pertama, check_out = `out` granted terakhir) | Siap produksi |

---

## 10. Skenario Pengujian

| # | Skenario | Hasil yang diharapkan |
|---|---|---|
| T1 | Tap kartu valid di reader MASUK (online, dalam jadwal) | Pintu buka, log `granted`, `direction=in` |
| T2 | Tap kartu valid di reader MASUK di luar jadwal | Ditolak `out_of_schedule`, `direction=in` |
| T3 | Tap kartu yang sama di reader KELUAR di luar jadwal | **Pintu buka**, log `granted`, `direction=out` |
| T4 | Tap kartu tidak terdaftar di reader KELUAR | Ditolak `unregistered`, `direction=out` |
| T5 | Tap kartu diblokir di reader KELUAR (online & offline) | Ditolak `blocked` (offline juga tercatat `blocked` setelah dikoreksi server) |
| T6 | Server mati → tap masuk & keluar → server hidup lagi | Validasi lokal, log antre; saat online log terkirim dengan **jam tap asli** & arah benar |
| T7 | Tap reader MASUK (server lambat ±3 s), lalu tap reader KELUAR selama menunggu | **Kedua tap diproses** berurutan (tap KELUAR aman di pending slot). Catatan: tap yang terjadi **tepat di jendela 800 ms** setelah relay berpindah tetap dibuang (perlu tap ulang) — perilaku ini didokumentasikan |
| T8 | Mode registrasi aktif → tap di reader KELUAR | **Pintu tetap terbuka normal**, UID **tidak** masuk form registrasi |
| T8b | Mode registrasi aktif → tap di reader MASUK | UID muncul di form registrasi |
| T9 | Kartu didekatkan ke reader luar — reader dalam ikut terbaca | Hanya 1 log, arah benar (dedupe D8 + uji pemasangan) |
| T10 | ESP32 firmware lama kirim tap kartu & tombol | Kartu → `direction=in`, `BUTTON` → `direction=out` |
| T11 | Filter Arah + Export CSV + Bersihkan Log (filter arah saja) di `logs.html` | Data sesuai filter, kolom "Arah" terisi, purge diterima |
| T12a | Putus suplai 12V dropbolt | Dropbolt terbuka (fail-safe) |
| T12b | Tekan/pecahkan break-glass | Pintu terbuka tanpa ESP32, log `manual_unlock` `direction=out` tercatat |
| T12c | Cabut power ESP32 saja (PSU 12V lock tetap hidup) | Pintu **tetap terkunci** (sesuai desain) → keluar lewat break-glass |
| T13 | Simulasikan respons server timeout setelah log tersimpan (ESP retry) | Hanya **1** baris log (idempotensi `event_id`) |
| T14 | ESP boot **tanpa WiFi** (jam tidak valid), tap beberapa kali, lalu WiFi nyala | Jam log ≈ jam tap asli (via `age_sec`) |
| T15 | Sync Odoo setelah ada log offline yang di-backdate | Semua log ter-sync (via `after_id`), tidak ada yang terlewat |
| T16 | Tap kartu valid di reader KELUAR saat server online | Pintu terbuka < 500 ms (local-first), log tetap masuk server |
| T17 | Tukar `SWAP_READERS = true` | Arah log ikut tertukar dengan benar tanpa ubah wiring |

---

## 11. Risiko & Mitigasi

| Risiko | Mitigasi |
|---|---|
| Cross-read antar reader (log arah salah) | Jarak ≥ 30 cm / pelat logam + dedupe software D8; uji T9 |
| Tap reader kedua tertunda saat Core 1 menunggu HTTP (maks ±4,5 s) | Pending slot per reader (tap tidak hilang), exit local-first (D7). Fase lanjut: pindahkan validasi online ke Core 0 dengan respons via queue |
| Tap di jendela ignore 800 ms setelah relay berpindah | Dibuang sebagai noise relay (didokumentasikan). Bisa dikecilkan `IGNORE_MS` setelah uji lapangan |
| Noise di kabel reader kedua | Filter pulsa existing (150–1500 µs) + parity per channel |
| Terkunci di dalam saat ESP/reader gagal | Break-glass hardware fail-safe (§4.2, §7); reader keluar tidak ikut mode registrasi |
| Jam log offline tidak akurat | `tapped_at` (NTP) → cadangan `age_sec` → validasi rentang di server |
| Log dobel karena retry | `event_id` + unique index |
| Antrean offline hilang saat listrik padam / reboot (RAM saja) | `TAP_QUEUE_SIZE` 64. Fase lanjut: persist ke LittleFS ring buffer |
| Sync Odoo melewatkan log offline | `after_id` (urut `id ASC`) + kolom `received_at` |
| Ukuran struct `TapEvent` naik → RAM queue | 64 slot × ±80 byte ≈ 5 KB — aman di ESP32-S3 |
| Nilai `EXIT_REQUIRE_SCHEDULE` firmware ≠ server | Dicatat di README. Fase lanjut: kirim lewat payload whitelist |

---

## 12. Fitur Lanjutan (Setelah Update Ini)
- **Anti-passback** per pintu (wajib keluar sebelum masuk lagi).
- **Hitung orang di dalam ruangan** (occupancy) dari selisih `in` − `out`.
- **Integrasi `hr.attendance` Odoo** pakai `direction` (check_in = tap `in` **granted** pertama, check_out = tap `out` **granted** terakhir).
- **Persist antrean offline** ke LittleFS agar tahan listrik padam.
- **Validasi online di Core 0** (Core 1 tidak pernah blocking HTTP).
- Flag `exit_only` di whitelist agar kartu `no_door_access` tetap bisa keluar saat offline.
- Flag per pintu `has_exit_reader` untuk armada campuran (sebagian pintu masih tanpa reader keluar).
- Registrasi mode per-ESP (lihat [multiesp32.md](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/multiesp32.md)).
