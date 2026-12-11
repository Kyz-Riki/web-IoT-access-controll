# 📋 PLANNING: Upload Firmware OTA Multi-ESP32 (Banyak IP Sekaligus)

> **Status:** Rencana masa depan (belum dieksekusi)
> **Target firmware:** `code esp32/kode-esp32s3-dev/` (`esp32:esp32:esp32s3`)
> **Target server:** `server/` (FastAPI)
> **Tanggal:** 2026-12-11

---

## 1. Latar Belakang & Tujuan

Saat jumlah pintu ESP32 masih 1–3 unit, upload OTA satu per satu lewat Arduino IDE masih cepat. Namun ketika armada sudah berkembang (5–20+ pintu), upload manual rawan:
- Lama (compile ulang atau klik satu-satu di menu Port).
- Lupa pintu mana yang sudah/belum di-update.
- mDNS Windows kadang tidak menampilkan seluruh device sekaligus.

Dokumen ini merangkum opsi **mass-OTA (1× compile → deploy ke banyak IP)** yang bisa diterapkan saat skala pintu bertambah.

---

## 2. Fondasi yang Sudah Siap di Proyek Ini

| Komponen | Kondisi saat ini | File |
|---|---|---|
| **1 firmware untuk semua pintu** | `ESP_ID` otomatis unik dari MAC (`esp-xxxxxx`), `OTA_HOSTNAME_CUSTOM ""` otomatis mengikuti `ESP_ID` | [config.h](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/config.h#L70-L159) |
| **OTA aman untuk dual-core** | `setupOTA()` jalan di Core 0 setelah WiFi connect; flag `otaInProgress` mengunci relay & menghentikan aktivitas reader/HTTP Core 1 selama flashing | [main_dev.ino](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/main_dev.ino#L285-L296) |
| **IP tiap ESP tercatat otomatis** | Heartbeat mengirim `ip_address`, disimpan di `doors.ip_address`, tampil di dashboard & tersedia di `GET /api/doors` | [api_client.cpp](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/code%20esp32/kode-esp32s3-dev/api_client.cpp#L237-L240), [doors.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/doors.py#L118) |
| **Toolchain lokal siap** | `arduino-cli.exe` (bawaan Arduino IDE) & `espota.py` (bawaan core `esp32`) sudah tersedia di PC | `Arduino15\packages\esp32\hardware\esp32\*\tools\espota.py` |

> **Belum ada (disarankan ditambah saat eksekusi nanti):**
> - Field `firmware_version` (mis. `#define FW_VERSION "2.1.0"`) di heartbeat & kolom `doors.firmware_version` → sangat penting untuk memverifikasi pintu mana yang sudah naik versi setelah mass-OTA.

---

## 3. Opsi Arsitektur Mass-OTA

### Opsi A — Skrip PowerShell + Daftar IP Manual *(Paling Cepat, Nol Perubahan Firmware/Server)*

Cocok untuk **3–15 pintu di 1 subnet WiFi yang sama**.

**Alur kerja:**
```mermaid
flowchart LR
    DEV["Compile 1x via arduino-cli"] --> BIN["main_dev.ino.bin"]
    BIN --> CANARY["1. Uji Canary (1 pintu dev)"]
    CANARY -->|"OK"| LOOP["2. Loop espota.py ke daftar IP"]
    LOOP --> REP["3. Laporan: Sukses / Gagal per IP"]
```

**Konsep skrip (`scripts/ota_deploy.ps1`):**
1. Salin sketch ke folder sementara bernama `main_dev/` dan compile **1 kali** menjadi `.bin`:
   ```powershell
   $cli = "$env:LOCALAPPDATA\Programs\Arduino IDE\resources\app\lib\backend\resources\arduino-cli.exe"
   & $cli compile --fqbn esp32:esp32:esp32s3 --output-dir ".\build_ota" ".\tmp_sketch\main_dev"
   ```
2. Cari `espota.py` secara otomatis dari `Arduino15`:
   ```powershell
   $espota = (Get-ChildItem "$env:LOCALAPPDATA\Arduino15\packages\esp32\hardware\esp32" -Recurse -Filter "espota.py" | Select-Object -First 1).FullName
   ```
3. Flash berurutan ke daftar IP target (bisa disimpan di `esp_targets.json` yang di-gitignore):
   ```powershell
   $targets = @(
       @{ name = "Pintu Dev";    ip = "192.168.1.40" }, # Canary pertama!
       @{ name = "Pintu Utama";  ip = "192.168.1.41" },
       @{ name = "Pintu Gudang"; ip = "192.168.1.42" }
   )
   $bin = ".\build_ota\main_dev.ino.bin"
   $pass = $env:OTA_PASSWORD # jangan hard-code password di repo

   foreach ($t in $targets) {
       Write-Host ">>> Flashing $($t.name) ($($t.ip))..."
       & python $espota -i $t.ip -p 3232 --auth=$pass -f $bin -t 20
       if ($LASTEXITCODE -eq 0) {
           Write-Host "[OK]   $($t.name) ($($t.ip))" -ForegroundColor Green
       } else {
           Write-Host "[FAIL] $($t.name) ($($t.ip))" -ForegroundColor Red
       }
   }
   ```
- **Catatan:** Jalankan berurutan (1 per 1) supaya aman untuk Windows Firewall & mudah dipantau. Untuk 10 pintu × ~15 detik ≈ hanya 2,5 menit total.

---

### Opsi B — Skrip PowerShell + Tarik Daftar IP Otomatis dari API Server *(Direkomendasikan untuk 5–30 Pintu)*

Pengembangan ringan dari Opsi A — tidak perlu merawat daftar IP manual (aman jika IP ESP32 berubah karena DHCP).

**Alur kerja:**
1. Skrip login ke `POST /api/auth/login` (akun `admin`/`owner`) untuk ambil JWT token.
2. Tarik daftar pintu terbaru dari `GET /api/doors`.
3. Filter hanya pintu dengan `is_online == true` dan `ip_address != null` (opsional: skip pintu yang `firmware_version` sudah sama dengan target!).
4. Tampilkan tabel daftar pintu + IP ke operator dan minta konfirmasi `Y/N` (dengan opsi `--canary <esp_id>` untuk flash 1 pintu dulu).
5. Eksekusi `espota.py` ke setiap IP, lalu tunggu ~10 detik dan polling ulang `GET /api/doors` untuk memastikan semua pintu kembali **Online** dengan versi baru.

---

### Opsi C — HTTP Pull OTA dari Server FastAPI *(Untuk Armada Besar / Beda Subnet / Beda Gedung)*

Jika suatu saat ESP32 berada di subnet/VLAN berbeda, di balik NAT, atau jumlahnya puluhan sehingga PC admin tidak bisa menembak UDP port `3232` secara langsung.

**Arsitektur (mengikuti pola `whitelist_version` yang sudah ada):**
```mermaid
flowchart LR
    ADMIN["Admin upload .bin di Dashboard"] --> SRV["FastAPI (/api/esp/firmware)"]
    ESP["ESP32 Heartbeat (30 dtk)"] -->|"balasan: firmware_version + sha256"| SRV
    ESP -->|"versi beda -> HTTP GET .bin"| SRV
    ESP -->|"verifikasi SHA-256 -> flash -> reboot"| BOOT["Self-test + Auto-Rollback"]
```

**Komponen yang dibutuhkan:**
1. **Server (`server/`):**
   - Endpoint upload firmware (khusus `owner`): simpan `.bin` di `server/data/firmware/`, hitung `sha256`, simpan metadata `target_version` (bisa global atau per `esp_id` untuk staged rollout / canary!).
   - Endpoint `GET /api/esp/firmware/download` untuk ESP32 mengunduh `.bin`.
   - Response `POST /api/esp/heartbeat` menyertakan `"firmware_version": "2.2.0"` dan `"firmware_sha256": "..."`.
2. **Firmware ESP32:**
   - Simpan `#define FW_VERSION "2.1.0"` dan kirim di heartbeat.
   - Jika versi server ≠ lokal (dan pintu sedang idle/terkunci): set `otaInProgress = true`, unduh via `HTTPUpdate` / `Update.h` dengan verifikasi SHA-256, lalu reboot.
   - Aktifkan **ESP-IDF OTA Rollback**: setelah boot, panggil `esp_ota_mark_app_valid_cancel_rollback()` **hanya** setelah WiFi + Wiegand + Relay berhasil init. Jika firmware baru crash/watchdog reboot, bootloader otomatis kembali ke firmware lama!

---

## 4. Perbandingan Opsi

| Kriteria | Opsi A (Manual IP + `espota.py`) | Opsi B (API `/api/doors` + `espota.py`) | Opsi C (HTTP Pull OTA dari Server) |
|---|---|---|---|
| **Effort implementasi** | Sangat kecil (1 file `.ps1`) | Kecil (1 file `.ps1` + `FW_VERSION`) | Sedang (endpoint server + `Update.h` ESP32 + UI) |
| **Perubahan firmware** | Tidak perlu | Minimal (tambah `FW_VERSION` di heartbeat) | Sedang (downloader + verifikasi SHA-256 + rollback) |
| **Tahan perubahan IP DHCP** | ❌ Harus edit daftar IP | ✅ Otomatis dari `doors.ip_address` | ✅ ESP32 yang pull ke server |
| **Beda subnet / VLAN / NAT** | ❌ Harus 1 subnet + port 3232 | ❌ Harus 1 subnet + port 3232 | ✅ Cukup bisa akses HTTP server |
| **Staged rollout / Canary** | Manual (taruh di urutan atas) | Opsi `--canary` di skrip | Bisa diatur per pintu dari Web Dashboard |
| **Rekomendasi kapan pakai** | 2–5 pintu | **5–25 pintu (1 jaringan lokal)** | >25 pintu atau multi-gedung/VLAN |

---

## 5. Praktik Aman Saat Mass-OTA (Wajib)

1. **Selalu Canary 1 Pintu Dulu:**
   - Flash ke 1 pintu uji/non-kritis dulu → pastikan online kembali, tap MASUK & KELUAR normal, log muncul di dashboard → baru lanjut ke seluruh pintu.
2. **Jadwalkan di Luar Jam Sibuk:**
   - Selama OTA (~15–30 detik per pintu), `otaInProgress` **mengunci dropbolt** dan menonaktifkan reader. Pastikan dilakukan saat lalu lintas pintu sepi; break-glass hardware NC tetap siaga sebagai jalur darurat.
3. **Verifikasi Pasca-Flash:**
   - Tambahkan `FW_VERSION` di heartbeat + tampilkan di kartu pintu dashboard agar langsung ketahuan jika ada 1–2 pintu yang gagal update.
4. **Simpan Log Hasil Deploy:**
   - Skrip deploy wajib menulis ringkasan `OK / FAILED` per `esp_id` + IP (mis. `ota_result_YYYYMMDD_HHMM.csv`) agar pintu yang gagal bisa langsung di-retry tanpa mengulang yang sudah sukses.
5. **Keamanan:**
   - Jangan pakai password default `"admin123"` di produksi — ganti `OTA_PASSWORD` yang kuat dan jangan commit password ke git (baca dari environment variable).
   - Untuk Opsi C: wajib verifikasi **SHA-256** sebelum reboot, dan endpoint upload firmware hanya boleh diakses role `owner`.
6. **Jaringan & Firewall Windows:**
   - Pastikan router tidak menyalakan *AP/Client Isolation* antar PC admin dan ESP32.
   - Izinkan `python.exe` / `espota.py` di Windows Firewall (Private network) agar ESP32 bisa membuka koneksi balik ke PC saat transfer OTA.

---

## 6. Roadmap Eksekusi (Saat Dibutuhkan Nanti)

| Tahap | Pekerjaan | Output |
|---|---|---|
| **Tahap 1 — Visibilitas Versi** | Tambah `FW_VERSION` di `config.h` + kirim di heartbeat + kolom `doors.firmware_version` + tampilkan di kartu pintu dashboard | Admin tahu versi firmware tiap ESP32 secara real-time |
| **Tahap 2 — Mass-OTA LAN (Opsi B)** | Buat skrip `scripts/ota_deploy.ps1` (compile 1×, tarik IP dari `/api/doors`, mode `--canary` & `--retry-failed`, verifikasi online ulang) | Update banyak pintu dalam 1 perintah |
| **Tahap 3 — Pull OTA (Opsi C, opsional)** | Endpoint upload/download `.bin` + SHA-256 di FastAPI + client Pull OTA + auto-rollback di ESP32 | Update jarak jauh lintas subnet/gedung langsung dari Dashboard |
