# 📋 PLANNING UPDATE: Ganti Push Button → 2 RFID Reader (Log Masuk & Keluar)

> **Target firmware:** `code esp32/kode-esp32s3-dev/` (ESP32-S3, Wiegand, dual-core FreeRTOS)
> **Target server:** `server/` (FastAPI + SQLite + dashboard Alpine.js)
> **Tanggal:** 2026-12-07

---

## 1. Ringkasan Kondisi Sekarang (Hasil Analisis)

| Komponen | Kondisi saat ini | Dampak ke update |
|---|---|---|
| **Reader RFID** | 1 reader Wiegand di `GPIO4 (D0)` / `GPIO5 (D1)` — [wiegand_reader.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/wiegand_reader.cpp) memakai **variabel global static + ISR yang hard-coded ke `PIN_D0/PIN_D1`** | Harus di-refactor jadi **multi-channel** (2 reader, 4 ISR) |
| **Push Button exit** | `GPIO15`, polling + debounce di `checkPushButton()` → log `uid="BUTTON"`, `reason="manual_unlock"` ([main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L327-L375)) | Diganti reader **KELUAR**; GPIO15 bisa dipakai ulang |
| **Event queue** | `TapEvent {type, uid, status, reason, accessLevel}` — **tidak ada info arah** | Tambah field `direction` |
| **Validasi online** | Core 1 kirim `POST /api/esp/tap` → server validasi per pintu + jadwal | Server perlu tahu arah untuk aturan keluar |
| **Validasi offline** | Whitelist di RAM/NVS, cek `admin` → aktif → jadwal ([access_control.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/access_control.cpp#L374-L421)) | Tambah parameter arah (keluar boleh skip jadwal) |
| **DB `access_logs`** | Kolom: uid, card_holder, division, access_level, status, denied_reason, door_name, door_id, timestamp — **tidak ada kolom arah** ([database.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/database.py#L54-L65)) | Migrasi tambah kolom `direction` |
| **Logs API / CSV** | Mengenali tombol lewat `uid == "BUTTON"` ([logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py#L90-L93)) | Tambah field + filter `direction`, kolom CSV "Arah" |
| **Dashboard** | `index.html` & `logs.html` kolom Waktu / Identitas / Pintu / Status | Tambah badge **MASUK / KELUAR** + filter arah |
| **Timestamp log offline** | Server pakai `now_local()` saat log **diterima**, bukan saat tap | ⚠️ Log keluar/masuk saat offline jadi jamnya salah → **perlu diperbaiki** (penting untuk absensi) |
| **Odoo (rencana)** | [PANDUAN_ODOO_SYNC_LOG.md](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/PANDUAN_ODOO_SYNC_LOG.md) — check_in/out ditebak dari tap pertama/terakhir | Dengan `direction`, check_in/out jadi akurat |

---

## 2. Konsep Baru

```mermaid
flowchart LR
    subgraph LUAR["Sisi Luar Pintu"]
        RIN["Reader MASUK (Wiegand)"]
    end
    subgraph DALAM["Sisi Dalam Pintu"]
        ROUT["Reader KELUAR (Wiegand)"]
    end
    RIN -->|"GPIO4 / GPIO5"| ESP["ESP32-S3"]
    ROUT -->|"GPIO15 / GPIO16"| ESP
    ESP -->|"GPIO6"| RELAY["Relay Dropbolt"]
    ESP -->|"POST /api/esp/tap + direction"| SRV["FastAPI Server"]
    SRV --> DB[("access_logs.direction = in / out")]
    SRV -->|"WebSocket"| WEB["Dashboard (badge MASUK / KELUAR)"]
```

- 1 ESP32 = 1 pintu = **2 reader** (masuk & keluar). Relay tetap satu.
- Setiap tap membawa `direction`: `"in"` atau `"out"`.
- Log lama (sebelum update) & remote unlock: `direction = NULL` (tampil "-").

---

## 3. Keputusan Desain (perlu konfirmasi)

| # | Pertanyaan | Rekomendasi default |
|---|---|---|
| D1 | **Aturan reader KELUAR**: perlu cek jadwal juga? | **Tidak.** Kartu terdaftar + aktif → boleh keluar kapan saja (supaya orang tidak terkunci di dalam saat lewat jam jadwal). Kartu tidak terdaftar / diblokir → ditolak. Dibuat konfigurable: `EXIT_REQUIRE_SCHEDULE false` |
| D2 | Kartu yang **tidak punya akses pintu ini** (`no_door_access`) boleh keluar? | **Boleh** (online). Offline: hanya kartu yang ada di whitelist lokal pintu tsb (lihat catatan §5.4) |
| D3 | Push button dibuang total? | **Jangan dibuang total.** Tetap sediakan **jalur darurat** (lihat §7 Safety). Di firmware, `PIN_BTN` jadi opsional (`-1` = nonaktif) |
| D4 | Anti-passback (tidak boleh masuk 2x tanpa keluar)? | **Belum** di fase ini — cukup dicatat. Bisa jadi fase lanjutan setelah data `direction` sudah ada |
| D5 | Registrasi kartu baru pakai reader yang mana? | **Dua-duanya** diterima saat mode registrasi |
| D6 | Pin reader KELUAR | `GPIO15 (D0)` & `GPIO16 (D1)` — GPIO15 bekas push button. Hindari GPIO 0/3/45/46 (strapping), 19/20 (USB), 26–37 (flash/PSRAM), 38/48 (RGB LED) |

---

## 4. Perubahan Hardware

### 4.1 Wiring Reader KELUAR (sama persis dengan reader MASUK)

| Kabel Reader | Ke |
|---|---|
| VCC (Merah) | +12V DC (PSU yang sama, pastikan arus cukup untuk 2 reader + dropbolt) |
| GND (Hitam) | GND bersama (common ground dengan ESP32) |
| D0 (Hijau) | R 1kΩ seri → **GPIO15** → R 2kΩ ke GND (voltage divider 5V→3.3V) |
| D1 (Kuning) | R 1kΩ seri → **GPIO16** → R 2kΩ ke GND |
| LED / Buzzer (opsional) | GPIO terpisah per reader, atau dibiarkan (reader auto-beep) |

### 4.2 Catatan Pemasangan

> [!WARNING]
> **Jangan pasang 2 reader persis membelakangi** di dinding yang sama. Medan RF bisa tembus dinding tipis/kaca → kartu di depan reader luar ikut terbaca reader dalam (log arah salah). Geser posisi **≥ 30 cm** atau beri pelat logam di belakang reader.

- Gunakan kabel **shielded / twisted pair** untuk D0/D1, terutama yang panjang (> 5 m).
- Hitung ulang kebutuhan arus PSU 12V (2 reader ≈ 2 × 100–150 mA + dropbolt).

---

## 5. Perubahan Firmware (`kode-esp32s3-dev`)

### 5.1 `config.h`
```cpp
// Reader MASUK (sisi luar)
#define PIN_IN_D0        4
#define PIN_IN_D1        5
// Reader KELUAR (sisi dalam) — menggantikan push button
#define PIN_OUT_D0       15
#define PIN_OUT_D1       16
#define ENABLE_EXIT_READER     true
#define SWAP_READERS           false  // true jika kabel reader terbalik (tanpa bongkar wiring)

// Push button jadi opsional (-1 = nonaktif)
#define PIN_BTN          -1

// Aturan keluar
#define EXIT_REQUIRE_SCHEDULE  false  // false = keluar tidak cek jadwal

// Feedback per reader (opsional)
#define RFID_IN_LED_PIN      -1
#define RFID_IN_BUZZER_PIN   -1
#define RFID_OUT_LED_PIN     -1
#define RFID_OUT_BUZZER_PIN  -1
```

### 5.2 `wiegand_reader.h/.cpp` — Refactor Multi-Channel
- Buat struct per channel:
  ```cpp
  struct WiegandChannel {
    uint8_t pinD0, pinD1;
    volatile uint64_t data;
    volatile uint8_t  bits;
    volatile uint32_t lastUs, fall0, fall1, rejected;
    portMUX_TYPE mux;
  };
  static WiegandChannel _ch[2];   // 0 = IN, 1 = OUT
  ```
- 4 ISR tipis (`_isrInD0`, `_isrInD1`, `_isrOutD0`, `_isrOutD1`) yang memanggil helper `IRAM_ATTR _handleEdge(ch, bitValue)` — logika filter pulsa/overlap **sama persis** dengan versi sekarang.
- Ganti `digitalRead()` di ISR → `gpio_get_level()` (lebih cepat & aman di IRAM).
- API baru:
  ```cpp
  enum ReaderId : uint8_t { READER_IN = 0, READER_OUT = 1 };
  void     wiegandInit();                                      // init semua reader aktif
  bool     wiegandCheckCard(ReaderId r, String &uid, uint8_t &bits);
  void     wiegandFlush(ReaderId r);
  void     wiegandFlushAll();
  uint32_t wiegandGetRejectedCount(ReaderId r);
  ```
- Parsing W26/W34 + parity dipindah ke fungsi bersama (tidak diduplikasi).

### 5.3 `main_dev.ino`
1. **Tipe arah:**
   ```cpp
   enum Direction : uint8_t { DIR_IN, DIR_OUT };
   inline const char* dirToStr(Direction d) { return d == DIR_OUT ? "out" : "in"; }
   ```
2. **`TapEvent`** tambah `char direction[4];` dan `uint32_t tsEpoch;` (waktu tap dari NTP, `0` jika belum sync).
3. **`loop()`**: polling kedua reader bergantian:
   ```cpp
   pollReader(READER_IN,  DIR_IN);
   if (ENABLE_EXIT_READER) pollReader(READER_OUT, DIR_OUT);
   ```
   - Anti double-tap **per reader** (`lastTapTime[2]`).
   - Saat `relayIsIgnoring()` → `wiegandFlushAll()`.
4. **`handleCardTap(uid, bits, dir)`**:
   - Mode registrasi → terima dari reader mana pun (D5).
   - Online → `apiSendTap(uid, dir)`.
   - Offline → `accessControlValidate(uid, dir, ...)` lalu queue `TapEvent` dengan `direction` + `tsEpoch`.
   - Feedback LED/buzzer ke reader yang di-tap.
5. **Hapus/opsionalkan** `checkPushButton()` & `handleManualUnlock()` → dibungkus `#if` / `if (PIN_BTN >= 0)` agar tetap bisa dipakai kalau ada tombol darurat ber-log.
6. Update banner Serial & README (pin & alur baru).

### 5.4 `access_control.h/.cpp`
- Signature baru: `accessControlValidate(const char* uid, Direction dir, AccessResult&, char* lvl, size_t)`.
- Jika `dir == DIR_OUT && !EXIT_REQUIRE_SCHEDULE` → setelah cek **terdaftar + aktif**, langsung `GRANTED` (skip jadwal).
- Catatan: whitelist lokal hanya berisi kartu yang punya akses ke pintu ini. Jadi saat **offline**, kartu `no_door_access` tetap ditolak di reader keluar. Ini diterima untuk fase ini (lihat jalur darurat §7). Opsional fase lanjut: tambahkan flag `exit_only` di payload whitelist.

### 5.5 `api_client.h/.cpp`
- `apiSendTap(uid, direction)` → body JSON tambah `"direction": "in"|"out"`.
- `apiSendTapLog(uid, status, reason, level, direction, tsEpoch)` → tambah `"direction"` dan `"tapped_at"` (epoch detik, hanya jika > 0).
- Ukuran `StaticJsonDocument<256>` masih cukup (cek ulang setelah tambah field).

---

## 6. Perubahan Server (`server/`)

### 6.1 Database — [database.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/database.py)
```sql
ALTER TABLE access_logs ADD COLUMN direction TEXT;          -- 'in' | 'out' | NULL
CREATE INDEX IF NOT EXISTS idx_access_logs_direction ON access_logs(direction);
```
- Ikuti pola migrasi `try/except` yang sudah ada.
- (Opsional) backfill log lama: `UPDATE access_logs SET direction='out' WHERE uid='BUTTON'` — karena push button = keluar.

### 6.2 Models — [models.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/models.py)
- `EspTapRequest`: tambah `direction: Optional[str] = "in"` dan `tapped_at: Optional[int] = None`.
  → **backward-compatible**: ESP firmware lama tanpa field ini tetap dianggap `"in"`.
- `AccessLogResponse`: tambah `direction: Optional[str] = None`.
- `LogPurgeRequest`: tambah `direction: Optional[str] = None`.

### 6.3 ESP Router — [esp.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/esp.py)
1. Normalisasi `direction` (`"in"`/`"out"`, selain itu → `"in"`).
2. **Validasi online arah keluar** (`direction == "out"`):
   - Tidak terdaftar → `deny / unregistered`
   - Diblokir → `deny / blocked`
   - Selain itu → `grant` (skip `no_door_access` & jadwal, sesuai D1/D2). Jadikan setting di `config.py`: `EXIT_REQUIRE_SCHEDULE = False`.
3. Arah masuk → logika existing tidak berubah.
4. `_save_log(...)` tambah parameter `direction` dan `timestamp` (pakai `tapped_at` jika `validated_locally` & valid, misal tidak lebih dari 7 hari ke belakang / tidak di masa depan; selain itu `now_local()`).
5. `_broadcast_tap(...)` tambah `direction` ke payload WebSocket.
6. Label `"BUTTON"` tetap didukung untuk log lama / tombol darurat.

### 6.4 Logs Router — [logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py)
- `_apply_log_filters` tambah parameter `direction` (`in` / `out`).
- `list_logs`, `count_logs`, `export_logs_csv`, purge → teruskan `direction`.
- CSV tambah kolom **"Arah"** (`Masuk` / `Keluar` / `-`).

### 6.5 Doors Router — [doors.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/doors.py#L379-L381)
- Insert log remote unlock: `direction = NULL` (tidak perlu ubah logika, cukup pastikan kolom ikut di INSERT bila diperlukan).

### 6.6 Dashboard Stats — [main.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/main.py#L113)
- (Opsional) tambah `entries_today` & `exits_today` (granted per arah) ke `/api/dashboard/stats`.

---

## 7. Safety — WAJIB Diperhatikan

> [!CAUTION]
> Mengganti push button dengan RFID berarti **orang di dalam bergantung pada ESP32 + reader + kartu untuk keluar**. Jika ESP32 hang, reader rusak, listrik padam, atau orang lupa bawa kartu → bisa **terkunci di dalam** (berbahaya saat kebakaran).

Rekomendasi minimal:
1. **Emergency break-glass / tombol darurat yang memutus power dropbolt secara langsung** (hardware, tidak lewat ESP32). Dropbolt harus tipe **fail-safe** (terbuka saat tanpa listrik).
2. Opsional: tombol darurat tsb juga disambungkan ke GPIO (`PIN_BTN`) supaya tetap tercatat di log sebagai `manual_unlock`, `direction='out'`.
3. Watchdog yang sudah ada (15 s) tetap dipertahankan.

---

## 8. Perubahan Dashboard (Frontend)

| Halaman | Perubahan |
|---|---|
| [logs.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/logs.html) | Kolom/badge **Arah** (🟢 `MASUK` ↘ / 🟠 `KELUAR` ↗ / `-`), dropdown filter **Arah**, ikut ke Export CSV & Bersihkan Log (mode filter) |
| [index.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/index.html) | Badge arah di tabel live feed (dari WebSocket `direction`), opsional kartu statistik Masuk/Keluar hari ini |
| [doors.html](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/static/doors.html) | (Opsional) info "2 reader aktif" dari heartbeat (`readers: 2`) |

---

## 9. Urutan Pengerjaan (Fase)

| Fase | Pekerjaan | Output |
|---|---|---|
| **1. Server (backward-compatible)** | Migrasi kolom `direction`, update models, `esp.py` (aturan keluar + `tapped_at`), `logs.py` (filter + CSV) | Server siap terima `direction`; ESP lama tetap jalan normal (default `in`) |
| **2. Dashboard** | Badge & filter arah di `logs.html` + `index.html` | Log masuk/keluar terlihat |
| **3. Firmware — driver** | Refactor `wiegand_reader` multi-channel, uji 2 reader via Serial saja (tanpa server) | Kedua reader terbaca terpisah, tanpa saling ganggu |
| **4. Firmware — logika** | `main_dev.ino`, `access_control`, `api_client` (direction + tsEpoch), push button opsional | Tap in/out tercatat ke server |
| **5. Hardware** | Pasang reader keluar + tombol darurat fail-safe | Instalasi fisik siap |
| **6. Testing & Dokumentasi** | Skenario di §10, update README firmware, `SKEMA_PROJECT.md`, `PANDUAN_ODOO_SYNC_LOG.md` (check_in = `in`, check_out = `out`) | Siap produksi |

---

## 10. Skenario Pengujian

| # | Skenario | Hasil yang diharapkan |
|---|---|---|
| T1 | Tap kartu valid di reader MASUK (online, dalam jadwal) | Pintu buka, log `granted`, `direction=in` |
| T2 | Tap kartu valid di reader MASUK di luar jadwal | Ditolak `out_of_schedule`, `direction=in` |
| T3 | Tap kartu yang sama di reader KELUAR di luar jadwal | **Pintu buka**, log `granted`, `direction=out` |
| T4 | Tap kartu tidak terdaftar di reader KELUAR | Ditolak `unregistered`, `direction=out` |
| T5 | Tap kartu diblokir di reader KELUAR | Ditolak `blocked` |
| T6 | Server mati → tap masuk & keluar | Validasi lokal, log antre; saat online log terkirim dengan **jam tap asli** (`tapped_at`) & arah benar |
| T7 | Tap di kedua reader hampir bersamaan | Kedua tap diproses (berurutan), tidak ada frame rusak / tertukar |
| T8 | Mode registrasi aktif → tap di reader KELUAR | UID muncul di form registrasi |
| T9 | Kartu didekatkan ke reader luar — reader dalam tidak boleh ikut membaca | Hanya 1 log, arah benar (uji cross-read) |
| T10 | ESP32 firmware lama (belum update) kirim tap | Server tetap terima, `direction=in` |
| T11 | Filter Arah + Export CSV di `logs.html` | Data sesuai filter, kolom "Arah" terisi |
| T12 | Cabut power ESP32 / tekan tombol darurat | Dropbolt terbuka (fail-safe) |

---

## 11. Risiko & Mitigasi

| Risiko | Mitigasi |
|---|---|
| Cross-read antar reader (log arah salah) | Jarak ≥ 30 cm / pelat logam; uji T9 |
| Tap reader kedua tertunda saat Core 1 menunggu HTTP (maks ~3 s `HTTP_TIMEOUT_MS`) | ISR tiap reader punya buffer sendiri sehingga frame tidak hilang; fase lanjut: pindahkan validasi online ke Core 0 dengan respon via queue |
| Noise di kabel reader kedua | Filter pulsa existing (150–1500 µs) + parity tetap dipakai per channel |
| Terkunci di dalam saat ESP/reader gagal | Tombol darurat hardware fail-safe (§7) |
| Jam log offline tidak akurat | `tapped_at` dari NTP ESP32 + validasi rentang di server |
| Ukuran struct `TapEvent` naik → RAM queue | 32 slot × ~70 byte ≈ 2,2 KB — aman di ESP32-S3 |

---

## 12. Fitur Lanjutan (Setelah Update Ini)
- **Anti-passback** per pintu (wajib keluar sebelum masuk lagi).
- **Hitung orang di dalam ruangan** (occupancy) dari selisih `in` − `out`.
- **Integrasi `hr.attendance` Odoo** pakai `direction` (check_in = tap `in` pertama, check_out = tap `out` terakhir).
- Registrasi mode per-ESP (lihat [multiesp32.md](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/multiesp32.md)).
