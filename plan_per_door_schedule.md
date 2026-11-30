# Planning — Jadwal Akses Per Pintu (Multi-Door Access) · Revisi 5

**Tujuan:** Fleksibel untuk dua kebutuhan sekaligus:
1. **Cara cepat saat ini (tanpa buat jadwal baru & tanpa edit karyawan):** cukup edit jadwal yang sudah ada, lalu centang tautannya ke **Pintu 1 & Pintu 2** atau **salah satunya saja**.
2. **Cara lanjutan (jam berbeda antar pintu):** buat jadwal terpisah untuk Pintu 1 & Pintu 2, terapkan **massal per divisi** sekaligus, dan tetap bisa **edit manual perorangan**.

> [!IMPORTANT]
> **ESP32 TIDAK perlu di-flash ulang.** Firmware sudah mengirim `esp_id` di `/whitelist`, `/tap`, `/heartbeat`. Server mengirim **whitelist khusus per pintu** dengan format JSON yang sama.

**Perubahan Revisi 5:**
- Tautan pintu di jadwal diubah dari pilihan tunggal menjadi **multi-pilih (checklist)**: **Semua Pintu**, atau **Pilih Pintu Tertentu** (bisa centang Pintu 1 saja, Pintu 2 saja, atau keduanya).
- Karena tidak perlu pre-seed `division_door_access` saat migrasi, **mengedit jadwal existing langsung berdampak ke semua karyawan yang memakainya** tanpa perlu menyentuh halaman Karyawan & Kartu.

---

## 1. Dua Alur Kerja yang Sama-Sama Didukung

### Jalur A — Cepat (Pakai jadwal yang sudah ada, tanpa ribet edit karyawan)
Cocok untuk **langsung dipakai habis update**:
1. Buka menu **Jadwal** (`schedule.html`) → klik **Edit** pada jadwal existing (misal `HRD` atau `PRODUKSI`).
2. Di bagian **Tautkan ke Pintu / ESP32**, pilih:
   - `( ) Semua Pintu` *(otomatis berlaku di semua pintu, termasuk pintu baru nanti)*
   - `(•) Pilih Pintu Tertentu:`
     - `[✓] Pintu 1 (esp-office)`
     - `[ ] Pintu 2 (esp-gudang)`
3. Klik **Simpan** → **langsung berlaku!**
   - Jika `HRD` hanya dicentang **Pintu 1**, semua karyawan `HRD` otomatis tetap masuk Pintu 1 sesuai jam HRD dan **otomatis ditolak di Pintu 2** (`Tidak punya akses pintu ini`) tanpa perlu edit karyawan satu per satu.
   - Jika `PRODUKSI` dicentang **Pintu 1 & Pintu 2**, semua karyawan `PRODUKSI` bisa masuk kedua pintu dengan jadwal existing tersebut.

### Jalur B — Lanjutan (Jam berbeda di Pintu 1 vs Pintu 2 + Massal + Perorangan)
Cocok kapan pun ingin **jam berbeda** antar pintu:

```mermaid
flowchart LR
    A["1. Buat Jadwal & Centang Pintu\n(menu Jadwal)"] --> B["2. Edit Massal per Divisi\n(1 aksi → Pintu 1 + Pintu 2)"]
    B --> C["3. Edit Manual Perorangan\n(pengecualian)"]
```

1. **Menu Jadwal:** buat `DIVISI A - P1` (centang Pintu 1, `08:00–17:00`) dan `DIVISI A - P2` (centang Pintu 2, `06:00–18:00`) — atau pakai tombol **Duplikat ke Pintu Lain**. *(Boleh juga memakai nama sama `DIVISI A` di 2 baris dengan tautan pintu berbeda.)*
2. **Menu Karyawan & Kartu → Edit Jadwal Massal:**
   - Target **Per Divisi** (bisa pilih beberapa divisi sekaligus) atau **Karyawan terpilih** (via checkbox).
   - Atur **Pintu 1** dan **Pintu 2** sekaligus dalam 1 modal *(dropdown tiap pintu otomatis tersaring hanya jadwal yang tertaut ke pintu itu / Semua Pintu, plus pilihan `Tidak diubah` & `⛔ Tidak ada akses`)*.
   - Tersedia **Preview dampak** sebelum simpan, dan default **mempertahankan jadwal manual perorangan** *(dengan opsi "Timpa juga")*.
   - Karyawan baru hasil tambah manual / Import Excel di divisi tersebut **otomatis** ikut aturan divisinya.
3. **Edit Manual Perorangan:** di modal **Edit Karyawan** → bagian **Jadwal per Pintu**, ubah pintu tertentu untuk orang tertentu (ditandai **✏️ Manual**). Tombol **↺** mengembalikan orang itu ke aturan divisi / bawaan.

---

## 2. Aturan Prioritas & Admin

| Prioritas | Sumber | Keterangan |
| :--- | :--- | :--- |
| 1 (tertinggi) | 🔒 **Admin** | **Wajib semua pintu 24/7**, tidak bisa diubah/diblokir per pintu |
| 2 | ✏️ **Manual perorangan** | Dari modal Edit Karyawan atau edit massal "karyawan terpilih" |
| 3 | 🏷️ **Divisi** | Dari edit massal per divisi (`division_door_access`) |
| 4 | ⚙️ **Bawaan Karyawan** | Dari `cards.access_level` yang sudah ada (langsung mengikuti checklist pintu pada jadwal tersebut!) |

```mermaid
flowchart TD
    A["Tap kartu di Pintu X"] --> B{"Terdaftar & aktif?"}
    B -- Tidak --> R1["DENY: unregistered / blocked"]
    B -- Ya --> AD{"Admin?"}
    AD -- Ya --> G["GRANT 24/7"]
    AD -- Tidak --> C{"Ada jadwal MANUAL di Pintu X?"}
    C -- Ya --> S["Level = manual"]
    C -- Tidak --> D{"Ada aturan DIVISI di Pintu X?"}
    D -- Ya --> S2["Level = divisi"]
    D -- Tidak --> M{"Mode pintu X"}
    M -- restricted --> R2["DENY: no_door_access"]
    M -- default --> S3["Level = bawaan karyawan\n(cards.access_level)"]
    S --> CK{"Diset Tidak ada akses?"}
    S2 --> CK
    S3 --> CK
    CK -- Ya --> R2
    CK -- Tidak --> L{"Level punya jadwal aktif\ndi database?"}
    L -- "Tidak sama sekali\n(legacy tanpa jadwal)" --> G2["GRANT (24 jam + warning UI)"]
    L -- Ya --> P{"Ada rule level tsb yang\ntertaut ke Pintu X / Semua Pintu?"}
    P -- "Tidak ada\n(hanya tertaut ke pintu lain)" --> R2
    P -- "Ya (prioritas rule khusus\nPintu X > Semua Pintu)" --> T{"Dalam hari & jam jadwal?"}
    T -- Ya --> G3["GRANT"]
    T -- Tidak --> R3["DENY: out_of_schedule"]
```

> [!NOTE]
> **Kunci fleksibilitas ada di blok `P` pada diagram di atas:**
> Jika jadwal `HRD` aktif di database tetapi hanya dicentang untuk **Pintu 1** (bukan Pintu 2), maka karyawan `HRD` yang mengetap di **Pintu 2** otomatis masuk ke cabang **"Tidak ada rule untuk Pintu 2" → `DENY: no_door_access`** (dan kartunya tidak dikirim ke whitelist ESP32 Pintu 2) — tanpa perlu mengubah data karyawan sama sekali.

### Aturan Admin (WAJIB)
- Dicek paling awal → **GRANT di semua pintu, 24/7**, termasuk pintu mode `restricted`.
- Server **menolak (`400`)** jadwal manual untuk admin; edit massal **melewati** admin dan melaporkan jumlah yang dilewati.
- Admin **selalu dimasukkan** ke whitelist setiap ESP32.
- Satu-satunya cara menolak admin adalah **menonaktifkan kartunya** (status *Blocked*).
- Pilihan `admin` tidak muncul di dropdown jadwal per pintu. Untuk non-admin yang butuh 24 jam di pintu tertentu, buat jadwal "24 Jam".

---

## 3. Desain Data

```sql
-- Cakupan pintu pada jadwal existing & baru
--   'all'      = Semua Pintu (default untuk semua jadwal lama hasil migrasi)
--   'selected' = Hanya pintu-pintu yang terdaftar di tabel schedule_doors
ALTER TABLE schedules ADD COLUMN door_scope TEXT NOT NULL DEFAULT 'all';

-- Relasi Many-to-Many: 1 jadwal bisa ditautkan ke 1 pintu, 2 pintu, atau beberapa pintu
CREATE TABLE IF NOT EXISTS schedule_doors (
    schedule_id INTEGER NOT NULL,
    door_id     INTEGER NOT NULL,
    UNIQUE(schedule_id, door_id)
);
CREATE INDEX IF NOT EXISTS idx_sd_schedule ON schedule_doors(schedule_id);
CREATE INDEX IF NOT EXISTS idx_sd_door     ON schedule_doors(door_id);

-- Aturan per DIVISI per PINTU (opsional, terisi saat pakai Edit Jadwal Massal per Divisi)
CREATE TABLE IF NOT EXISTS division_door_access (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    door_id      INTEGER NOT NULL,
    division     TEXT NOT NULL,            -- cocok case-insensitive dengan cards.division
    access_level TEXT,                     -- nama jadwal; NULL jika allowed = 0
    allowed      INTEGER NOT NULL DEFAULT 1,  -- 0 = Tidak ada akses
    created_at   DATETIME NOT NULL,
    updated_at   DATETIME NOT NULL,
    UNIQUE(door_id, division)
);
CREATE INDEX IF NOT EXISTS idx_dda_door ON division_door_access(door_id);

-- Override MANUAL per KARYAWAN per PINTU (opsional, terisi saat Edit Manual Perorangan)
CREATE TABLE IF NOT EXISTS card_door_access (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    card_id      INTEGER NOT NULL,
    door_id      INTEGER NOT NULL,
    access_level TEXT,
    allowed      INTEGER NOT NULL DEFAULT 1,
    created_at   DATETIME NOT NULL,
    updated_at   DATETIME NOT NULL,
    UNIQUE(card_id, door_id)
);
CREATE INDEX IF NOT EXISTS idx_cda_door ON card_door_access(door_id);
CREATE INDEX IF NOT EXISTS idx_cda_card ON card_door_access(card_id);

ALTER TABLE doors       ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'default';  -- 'default' | 'restricted'
ALTER TABLE access_logs ADD COLUMN door_id INTEGER;   -- filter log per pintu
```

---

## 4. Migrasi: Nol Perubahan Data & Langsung Fleksibel

### Sesaat setelah update
- **Semua 10 jadwal lama:** otomatis memiliki `door_scope = 'all'` (**Semua Pintu**) → langsung berlaku di Pintu 1 dan Pintu 2.
- **Semua 187 karyawan lama:** `cards.access_level` dan `cards.division` **tidak diubah**. Di tabel karyawan, kolom **Pintu 1** & **Pintu 2** langsung terisi jadwal mereka sekarang.
- **`division_door_access` & `card_door_access`:** kosong saat awal → sistem berjalan **100% sama seperti sebelum update**.
- **Mau langsung batasi pintu tanpa bikin jadwal baru?** Tinggal buka menu **Jadwal**, edit jadwal existing, centang Pintu 1 saja / Pintu 2 saja / keduanya → selesai!

**Contoh efek instan setelah edit 1 jadwal existing (`HRD` hanya dicentang Pintu 1):**

| Karyawan | Divisi | Pintu 1 | Pintu 2 |
| :--- | :--- | :--- | :--- |
| Budi | PRODUKSI | PRODUKSI *(Semua Pintu)* | PRODUKSI *(Semua Pintu)* |
| Sari | HRD | HRD *(Pintu 1)* | ⛔ Tidak ada akses |
| Pak Joko | — | 🔒 Admin 24/7 | 🔒 Admin 24/7 |

> [!TIP]
> **Aman untuk memori & batas ESP32:** setiap ESP32 hanya menerima **kartu yang boleh masuk & jadwal yang berlaku di pintunya sendiri** (Pintu 1 tidak menerima jadwal khusus Pintu 2). Jadi walaupun total jadwal di server nanti bertambah jadi 20–30+, tiap ESP32 tetap hanya menyimpan jadwal pintunya sendiri — aman di batas `MAX_SCHEDULES` (firmware lama `20` maupun baru `40`) tanpa flash ulang.

### Pintu baru (ESP32 baru dipasang setelah update)
- Otomatis terdaftar dengan `access_mode = 'default'`.
- Jadwal bertipe `Semua Pintu` otomatis mencakup pintu baru; jadwal bertipe `Pilih Pintu Tertentu` tetap ketat pada pintu yang dicentang (bisa dicentang tambahan kapan saja di menu Jadwal).

### Langkah di server produksi
| Fase | Aksi |
| :--- | :--- |
| 0. Backup & Audit | `cp data/door_access.db data/door_access.backup-$(date +%Y%m%d-%H%M).db`, cek data produksi |
| 1. Deploy | Salin kode → `sudo systemctl restart access-control` → migrasi skema otomatis (idempotent) |
| 2. Verifikasi | Tabel karyawan menampilkan kolom Pintu 1 & Pintu 2 terisi, tap kartu sama persis seperti sebelum update |
| 3. Atur cepat / bertahap | Edit checklist pintu di jadwal existing (Jalur A), atau buat jadwal terpisah + Edit Massal (Jalur B) |

### Rollback
| Tingkat | Cara |
| :--- | :--- |
| 1 jadwal | Edit jadwal → kembalikan ke **Semua Pintu** |
| 1 karyawan | Tombol ↺ "Kembalikan ke aturan divisi / bawaan" |
| 1 pintu | Tombol "Reset Pintu" (hapus aturan divisi/manual pintu itu, mode → `default`) |
| Darurat | Restore file backup Fase 0 |

---

## 5. Tampilan Tabel Karyawan (`cards.html`)

| Nama | Divisi | UID | **Pintu 1** | **Pintu 2** | Status | Aksi |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| ☐ Budi | PRODUKSI | A1B2C3 | PRODUKSI | PRODUKSI | Aktif | ✏️ |
| ☐ Sari | HRD | B2C3D4 | HRD | ⛔ Tidak ada akses | Aktif | ✏️ |
| ☐ Rina | HRD | D4E5F6 | HRD | ✏️ 24 JAM | Aktif | ✏️ |

- Kolom per pintu dibuat dinamis sesuai jumlah pintu (`table-fixed`, tanpa scroll horizontal; jika >3 pintu diringkas jadi badge + tooltip).
- Ikon **✏️** = jadwal manual perorangan; **🏷️** = aturan divisi (dari Edit Massal); polos = bawaan karyawan (`cards.access_level`).
- Checkbox multi-pilih + filter per pintu / manual / tidak ada akses.

---

## 6. Perubahan Backend

### 6.1 `database.py`
- Migrasi idempotent: `schedules.door_scope`, tabel `schedule_doors`, `division_door_access`, `card_door_access`, `doors.access_mode`, `access_logs.door_id`.
- Helper inti:
  - `get_door_schedule_rules(db, access_level, door_id)` → mengembalikan `(has_any_active_rule, matching_rules_for_door)` dengan prioritas rule `'selected'` yang mencakup `door_id` di atas rule `'all'`.
  - `get_effective_access(db, card, door)` → mengembalikan `(allowed, level, source, reason)` sesuai diagram prioritas Bagian 2 (memeriksa `admin` paling awal, lalu `manual` → `division` → `default`, lalu memvalidasi apakah `level` tertaut ke `door.id`).
  - `validate_level_for_door(db, access_level, door_id)` → memastikan jadwal yang dipasang ke suatu pintu memang tertaut ke pintu itu atau `Semua Pintu` (tolak `400` jika milik pintu lain).
- Pembersihan manual saat hapus jadwal / kartu / pintu (proyek tidak memakai `PRAGMA foreign_keys`).

### 6.2 `routers/esp.py`
| Fungsi | Perubahan |
| :--- | :--- |
| `_build_whitelist_payload(db, door)` | Pakai `get_effective_access()` untuk menyaring kartu per pintu (admin selalu ikut; kartu yang jadwalnya tidak tertaut ke pintu ini **tidak dikirim**). Hanya kirim rule jadwal yang berlaku untuk `door.id` dan dipakai kartu di pintu ini; alias `S1..Sn` deterministik per pintu |
| `get_whitelist(esp_id)` | Pintu belum terdaftar → perilaku default (jadwal `all`) |
| `handle_heartbeat()` | `whitelist_version` dihitung per pintu; perubahan jadwal yang hanya tertaut ke Pintu 2 tidak memicu sync di Pintu 1 |
| `handle_tap()` online/offline | Pakai `get_effective_access()` + `get_door_schedule_rules()`, alasan baru `no_door_access`, simpan `door_id` di log |

### 6.3 Endpoint baru & diperbarui (role `owner` / `admin`)
| Method & Path | Fungsi |
| :--- | :--- |
| `GET /api/schedules?door_id=...` *(update)* | Filter jadwal per pintu (`door_id=1`, `door_id=all`, atau semua); sertakan `door_scope`, `door_ids[]`, `doors[]` (nama + `esp_id`), serta jumlah karyawan terdampak |
| `GET /api/schedules/levels?door_id=...` *(update)* | Daftar nama jadwal yang sah untuk pintu tertentu (tertaut ke `door_id` itu atau `all`) — dipakai dropdown Edit Massal & Edit Karyawan |
| `POST /api/schedules` & `PUT /api/schedules/{id}` *(update)* | Terima `door_scope` (`"all"` \| `"selected"`) dan `door_ids: list[int]`. Jika `"selected"`, wajib minimal 1 `door_id` valid. Saat melepas pintu dari jadwal yang sudah dipakai khusus di `division_door_access`/`card_door_access`, minta konfirmasi atau tolak `400` dengan pesan jelas |
| `POST /api/schedules/{id}/duplicate` | Duplikat jadwal ke pilihan pintu lain dengan cepat |
| `POST /api/access/bulk/preview` | Hitung dampak edit massal (berubah, manual dipertahankan, admin dilewati) |
| `POST /api/access/bulk` | Terapkan edit massal per divisi / karyawan terpilih untuk beberapa pintu sekaligus |
| `GET /api/access/matrix` | Ringkasan Divisi × Pintu |
| `GET` / `PUT /api/cards/{id}/doors` | Lihat/simpan jadwal manual per pintu (`400` untuk admin atau jadwal yang tidak tertaut ke pintu tersebut) |
| `DELETE /api/cards/{id}/doors/{door_id}` | ↺ Kembalikan ke aturan divisi / bawaan |
| `POST /api/doors/{id}/copy-from/{src_id}` | Salin aturan divisi dari pintu lain |
| `POST /api/doors/{id}/reset` | Reset pintu |
| `PUT /api/doors/{id}` *(update)* | Field `access_mode` |

### 6.4 Router lain
- `cards.py`: `GET /api/cards` mengembalikan `door_access: [{door_id, door_name, level, allowed, source}]` dalam 1 query batch; filter per pintu / manual / tidak ada akses.
- `schedules.py`:
  - **Rename jadwal:** jika jadwal bertipe `'selected'` hanya di subset pintu tertentu, cascade rename hanya menyentuh pintu-pintu tersebut (atau seluruh referensi yang cocok bila `'all'`).
  - **Hapus jadwal:** ditolak (`400`) jika itu rule terakhir yang masih dipakai aktif oleh aturan divisi/manual pintu terkait.
- `logs.py`: filter pintu + label `no_door_access`, export CSV ikut.

---

## 7. Perubahan Frontend (Tailwind v2.2.19 + Alpine.js + `UIAlert`)

| Halaman | Perubahan |
| :--- | :--- |
| **`schedule.html`** | Form Tambah/Edit punya pilihan **"Tautkan ke Pintu / ESP32"**: radio `Semua Pintu` vs `Pilih Pintu Tertentu` + **checkbox tiap pintu** (`[✓] Pintu 1`, `[✓] Pintu 2`, dst.). Tab filter pintu (`Semua \| Pintu 1 \| Pintu 2 \| Semua Pintu`), badge pintu di tiap jadwal, info jumlah karyawan terdampak saat ubah tautan pintu, tombol **Duplikat ke Pintu Lain** |
| **`cards.html`** | Kolom jadwal per pintu, checkbox multi-pilih, modal **Edit Jadwal Massal** (dropdown tiap pintu tersaring otomatis + preview), bagian **Jadwal per Pintu** di modal Edit (terkunci untuk admin), filter baru. Menggantikan "Bulk Level per Divisi" lama |
| **`doors.html` (baru)** "Pintu & Akses" | Daftar pintu + mode akses, **Matriks Divisi × Pintu**, Salin dari Pintu Lain, Reset Pintu |
| **`logs.html`** | Filter pintu, label alasan baru |
| Navbar | Menu "Pintu & Akses" |

---

## 8. Tahapan Pengerjaan

| Fase Dev | Pekerjaan |
| :--- | :--- |
| 1 | Skema (`door_scope`, `schedule_doors`, `division_door_access`, `card_door_access`, `doors.access_mode`), helper `get_door_schedule_rules()`, `get_effective_access()`, `validate_level_for_door()` + unit test seluruh jalur |
| 2 | `esp.py` per pintu (filter kartu & jadwal per `door_id` + prioritas `'selected'` > `'all'`) + tes keputusan tap & batas jadwal ESP32 |
| 3 | Update `schedules.py` (multi-door checklist, validasi, duplikat, cascade) + endpoint edit massal, per karyawan, matriks, salin/reset |
| 4 | `schedule.html` (checklist pintu + tab filter + duplikat), `cards.html` (kolom per pintu, modal massal, modal edit), `doors.html`, `logs.html` |
| 5 | E2E dengan 2 `esp_id` simulasi |
| 6 | Deploy produksi (Fase 0–3 di bagian 4) |

### Skenario Uji Wajib
1. **Setelah migrasi (tanpa edit apa pun):** jadwal lama bertipe `Semua Pintu`, semua karyawan tampil punya jadwal Pintu 1 & 2, keputusan tap **100% sama** seperti sebelum update.
2. **Jalur Cepat (edit jadwal existing saja):** edit `HRD` → centang hanya **Pintu 1** (tanpa sentuh halaman Karyawan) → karyawan HRD langsung **GRANT** di Pintu 1, **DENY (`no_door_access`)** di Pintu 2, dan kartu HRD hilang dari whitelist ESP32 Pintu 2.
3. **Multi-centang:** edit `PRODUKSI` → centang **Pintu 1 & Pintu 2** → karyawan PRODUKSI **GRANT** di kedua pintu sesuai jamnya.
4. **Jalur Lanjutan (Edit Massal):** buat `DIVISI A - P1` (Pintu 1: 08–17) & `DIVISI A - P2` (Pintu 2: 06–18) → Edit Massal Divisi A → jam 18:30 Senin: Pintu 1 **DENY**, Pintu 2 **GRANT**; whitelist Pintu 1 tidak memuat jadwal Pintu 2.
5. **Validasi ketat tautan pintu:** mencoba memasang jadwal yang hanya dicentang Pintu 2 ke Pintu 1 → ditolak `400`.
6. **Manual perorangan:** Rina (HRD, yang jadwal divisinya hanya Pintu 1) diberi override manual Pintu 2 = `24 Jam` → Rina **GRANT** di Pintu 2 sementara HRD lain tetap **DENY**; Edit Massal "Pertahankan" tidak menimpa Rina; tombol ↺ mengembalikannya.
7. **Karyawan baru:** hasil import Divisi A langsung ikut jadwal Pintu 1 & Pintu 2 divisinya.
8. **Admin wajib 24/7:** GRANT jam 03:00 di semua pintu (termasuk `restricted`); override admin → `400`; Edit Massal → admin dilewati.
9. **Isolasi sinkronisasi:** edit jadwal yang hanya tertaut ke Pintu 2 → hanya `whitelist_version` Pintu 2 yang berubah (Pintu 1 tetap).
10. **Tap offline:** log tersinkron dengan jadwal & alasan per pintu yang benar.

---

## 9. Keputusan

| # | Pertanyaan | Status |
| :--- | :--- | :--- |
| 1 | Admin semua pintu 24/7 | ✅ Wajib |
| 2 | Jalur Cepat: edit jadwal existing → centang 2 pintu / salah satu saja (tanpa ribet edit karyawan) | ✅ Masuk desain |
| 3 | Jalur Lanjutan: buat jadwal terpisah + Edit Massal per Divisi + Edit Manual Perorangan | ✅ Masuk desain |
| 4 | Edit massal: jadwal manual **dipertahankan** secara default (opsi timpa tersedia) | Rekomendasi — mohon konfirmasi |
| 5 | Mode default untuk ESP32 baru: `default` (pakai jadwal bawaan) | Rekomendasi |
| 6 | Jadwal tanpa jam aktif = bebas 24 jam (perilaku sekarang) | Rekomendasi: tetap, beri peringatan ⚠️ di UI |
