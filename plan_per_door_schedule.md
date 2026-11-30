# Planning — Jadwal Akses Per Pintu (Multi-Door Access) · Revisi 4

**Tujuan:** Setelah update, **setiap karyawan langsung punya jadwal untuk Pintu 1 dan Pintu 2**. Saat membuat jadwal, admin bisa **langsung menautkannya ke ESP32/Pintu tertentu** (Pintu 1, Pintu 2, atau Semua Pintu), lalu menerapkannya **massal per divisi** sekaligus untuk Pintu 1 & 2, sambil tetap bisa **edit manual perorangan**.

> [!IMPORTANT]
> **ESP32 TIDAK perlu di-flash ulang.** Firmware sudah mengirim `esp_id` di `/whitelist`, `/tap`, `/heartbeat`. Server mengirim **whitelist khusus per pintu** dengan format JSON yang sama.

**Perubahan Revisi 4:**
- Tautan **`Pintu / ESP32`** pada saat membuat jadwal di menu **Jadwal** bukan lagi sekadar label UI, melainkan **ikatan resmi (`schedules.door_id`)** yang divalidasi di dropdown, API, pengecekan tap, dan whitelist ESP32.

---

## 1. Alur Kerja (sesuai kebutuhan)

```mermaid
flowchart LR
    A["1. Buat Jadwal & Pilih ESP32\n(menu Jadwal)"] --> B["2. Edit Massal per Divisi\n(1 aksi → Pintu 1 + Pintu 2)"]
    B --> C["3. Edit Manual Perorangan\n(pengecualian)"]
```

### Langkah 1 — Buat jadwal & tautkan ke ESP32/Pintu
Di menu **Jadwal** (`schedule.html`), form Tambah/Edit Jadwal punya pilihan **"Tautkan ke Pintu / ESP32"**:

| Nama Jadwal | Pintu / ESP32 | Hari | Jam |
| :--- | :--- | :--- | :--- |
| `DIVISI A - PINTU 1` *(atau `DIVISI A`)* | **Pintu 1** (`esp-office`) | Sen–Jum | 08:00–17:00 |
| `DIVISI A - PINTU 2` *(atau `DIVISI A`)* | **Pintu 2** (`esp-gudang`) | Sen–Sab | 06:00–18:00 |
| `SHIFT LAMA` *(hasil migrasi)* | **Semua Pintu (Global)** | Sen–Jum | 08:00–17:00 |

**Aturan tautan jadwal ↔ pintu:**
- **Tersaring ketat di UI & API:** Saat memilih jadwal untuk **Pintu 1**, hanya jadwal yang ditautkan ke **Pintu 1** dan **Semua Pintu (Global)** yang muncul. Jadwal milik Pintu 2 tidak muncul dan akan **ditolak server (`400`)** jika dipaksa dipasang ke Pintu 1.
- **Nama fleksibel:** Boleh pakai nama berbeda (`DIVISI A - PINTU 1` & `DIVISI A - PINTU 2`) **atau** nama yang sama persis (`DIVISI A` di Pintu 1 dan `DIVISI A` di Pintu 2 dengan jam berbeda) — keduanya berjalan tanpa bentrok.
- **Prioritas rule jika nama sama:** Jika ada rule khusus `Pintu 1` sekaligus rule `Global` dengan nama sama, Pintu 1 otomatis memakai rule khusus `Pintu 1`.
- **Tab Filter & Duplikat:** Di `schedule.html` tersedia tab `Semua | Pintu 1 | Pintu 2 | Global` serta tombol **"Duplikat ke Pintu Lain"** untuk menyalin jadwal Pintu 1 ke Pintu 2 dalam 1 klik.

### Langkah 2 — Edit massal per divisi (satu kali simpan, semua pintu)
Di halaman **Karyawan & Kartu** → tombol **"Edit Jadwal Massal"**:

```
┌──────────────── Edit Jadwal Massal ────────────────┐
│ Target : (•) Per Divisi   ( ) Karyawan terpilih (✓) │
│ Divisi : [✓ DIVISI A] [  DIVISI B] [  HRD] ...      │
│                                                     │
│ Pintu 1 (esp-office) : [ DIVISI A - PINTU 1   ▼ ]   │
│   ↳ hanya tampil jadwal Pintu 1 & Global            │
│ Pintu 2 (esp-gudang) : [ DIVISI A - PINTU 2   ▼ ]   │
│   ↳ hanya tampil jadwal Pintu 2 & Global            │
│   (pilihan lain: Tidak diubah / ⛔ Tidak ada akses) │
│                                                     │
│ Karyawan dengan jadwal MANUAL di divisi ini:        │
│ (•) Pertahankan jadwal manual mereka (3 orang)      │
│ ( ) Timpa juga — semua ikut jadwal divisi           │
│                                                     │
│ Preview: 42 karyawan · Pintu 1 berubah 42 ·         │
│          Pintu 2 berubah 39 · 3 manual dipertahankan│
│ Admin (1) dilewati — selalu semua pintu 24/7        │
│                          [Batal]  [Simpan & Terapkan]│
└─────────────────────────────────────────────────────┘
```

- **Per Divisi** → disimpan sebagai **aturan divisi**, sehingga **karyawan baru** di Divisi A (dari import Excel atau tambah manual) **otomatis** ikut jadwal Pintu 1 & Pintu 2 ini.
- **Karyawan terpilih** → centang beberapa orang di tabel, lalu terapkan jadwal per pintu ke mereka saja (disimpan sebagai jadwal manual).
- Bisa pilih **beberapa divisi sekaligus** dan pintu yang diset **"Tidak diubah"** tidak disentuh.

### Langkah 3 — Edit manual perorangan
Modal **Edit Karyawan** → bagian **"Jadwal per Pintu"**:

| Pintu / ESP32 | Jadwal *(tersaring per pintu)* | Sumber |
| :--- | :--- | :--- |
| Pintu 1 (`esp-office`) | `[ DIVISI A - PINTU 1 ▼ ]` | 🏷️ Ikut Divisi |
| Pintu 2 (`esp-gudang`) | `[ SUPERVISOR 24 JAM ▼ ]` | ✏️ Manual · [↺ Kembalikan ke jadwal divisi] |

- Mengubah dropdown otomatis membuat **jadwal manual** untuk orang itu di pintu itu.
- Tombol **↺** menghapus jadwal manual sehingga karyawan kembali ikut jadwal divisinya.
- Jadwal manual **tidak tertimpa** edit massal, kecuali dipilih opsi "Timpa juga".

---

## 2. Aturan Prioritas & Admin

| Prioritas | Sumber | Keterangan |
| :--- | :--- | :--- |
| 1 (tertinggi) | 🔒 **Admin** | **Wajib semua pintu 24/7**, tidak bisa diubah/diblokir per pintu |
| 2 | ✏️ **Manual perorangan** | Dari modal Edit Karyawan atau edit massal "karyawan terpilih" |
| 3 | 🏷️ **Divisi** | Dari edit massal per divisi |
| 4 | ⚙️ **Default** | Pengaman: jika divisi belum diatur di pintu itu (misal divisi baru), dipakai `cards.access_level` dan ditandai ⚠️ *"Belum diatur"* |

```mermaid
flowchart TD
    A["Tap kartu di Pintu X"] --> B{"Terdaftar & aktif?"}
    B -- Tidak --> R1["DENY: unregistered / blocked"]
    B -- Ya --> AD{"Admin?"}
    AD -- Ya --> G["GRANT 24/7"]
    AD -- Tidak --> C{"Ada jadwal MANUAL di Pintu X?"}
    C -- Ya --> S["Pakai jadwal manual"]
    C -- Tidak --> D{"Ada jadwal DIVISI di Pintu X?"}
    D -- Ya --> S2["Pakai jadwal divisi"]
    D -- Tidak --> M{"Mode pintu X"}
    M -- restricted --> R2["DENY: no_door_access"]
    M -- default --> S3["Pakai jadwal default karyawan"]
    S --> CK{"Tidak ada akses?"}
    S2 --> CK
    S3 --> CK
    CK -- Ya --> R2
    CK -- Tidak --> T{"Cek rule jadwal Pintu X\n(prioritas door_id=X, fallback Global)"}
    T -- "Dalam jam jadwal" --> G2["GRANT"]
    T -- "Di luar jam jadwal" --> R3["DENY: out_of_schedule"]
```

### Aturan Admin (WAJIB)
- Dicek paling awal → **GRANT di semua pintu, 24/7**, termasuk pintu mode `restricted`.
- Server **menolak (`400`)** jadwal manual untuk admin; edit massal **melewati** admin dan menampilkan jumlah yang dilewati.
- Admin **selalu dimasukkan** ke whitelist setiap ESP32.
- Satu-satunya cara menolak admin adalah **menonaktifkan kartunya** (status *Blocked*).
- Pilihan `admin` tidak muncul di dropdown jadwal per pintu. Untuk non-admin yang butuh 24 jam di pintu tertentu, buat jadwal "24 Jam" (bisa ditautkan ke pintu tersebut atau Global).

---

## 3. Desain Data

Tabel `schedules` tetap mempertahankan struktur utamanya, ditambah kolom ikatan pintu `door_id`.

```sql
-- Tautan jadwal ke ESP32/Pintu tertentu (NULL = Semua Pintu / Global)
ALTER TABLE schedules ADD COLUMN door_id INTEGER;
CREATE INDEX IF NOT EXISTS idx_schedules_door ON schedules(door_id);

-- Jadwal per DIVISI per PINTU (hasil edit massal per divisi)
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

-- Jadwal MANUAL per KARYAWAN per PINTU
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

-- Penanda migrasi sekali jalan (idempotent)
CREATE TABLE IF NOT EXISTS app_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

ALTER TABLE doors       ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'default';  -- 'default' | 'restricted'
ALTER TABLE access_logs ADD COLUMN door_id INTEGER;   -- filter log per pintu
```

---

## 4. Migrasi: Semua Karyawan Langsung Punya Jadwal Pintu 1 & 2

### Prinsip
- **Jadwal lama (10 grup yang sudah ada):** otomatis mendapat `door_id = NULL` (**Semua Pintu / Global**) sehingga langsung sah dipakai di Pintu 1 maupun Pintu 2 tanpa duplikasi.
- **`cards.access_level` & `cards.division`:** tidak diubah.
- **Pengisian otomatis saat migrasi:** untuk setiap pintu yang terdaftar di tabel `doors`, sistem otomatis membuat baris `division_door_access` sesuai jadwal yang dipakai tiap divisi sekarang. Jika ada karyawan yang jadwalnya berbeda dari mayoritas divisinya, otomatis dibuatkan `card_door_access` agar aksesnya tidak berubah.

**Hasil langsung setelah update** (contoh):

| Karyawan | Divisi | Pintu 1 | Pintu 2 |
| :--- | :--- | :--- | :--- |
| Budi | DIVISI A | 🏷️ DIVISI A *(Global)* | 🏷️ DIVISI A *(Global)* |
| Sari | HRD | 🏷️ HRD *(Global)* | 🏷️ HRD *(Global)* |
| Pak Joko | — | 🔒 Admin 24/7 | 🔒 Admin 24/7 |

Akses di lapangan **100% sama seperti sebelum update**. Setelah itu kamu tinggal:
1. Buat jadwal baru di menu **Jadwal** dan pilih pintu tujuannya (misal `DIVISI A - PINTU 1` → **Pintu 1**, `DIVISI A - PINTU 2` → **Pintu 2**).
2. Buka **Edit Jadwal Massal**, pilih `DIVISI A`, pasang jadwal Pintu 1 & Pintu 2 sekaligus, simpan.

> [!TIP]
> **Aman untuk memori & batas ESP32:** setiap ESP32 hanya menerima **jadwal yang benar-benar berlaku dan dipakai di pintunya sendiri** (Pintu 1 tidak menerima jadwal khusus Pintu 2). Walaupun total jadwal di server menjadi 20–30+, tiap ESP32 tetap hanya menyimpan ~10 jadwal — aman di bawah batas `MAX_SCHEDULES` (firmware lama `20` maupun firmware baru `40`) tanpa perlu flash ulang.

> [!NOTE]
> Data lokal (salinan, dicek 30-11-2026): 187 karyawan, 1 admin, 10 jadwal, dan **semua divisi sama dengan nama jadwalnya**. Jadi migrasi cukup membuat **10 baris per pintu** tanpa satu pun jadwal manual. Karyawan yang belum punya divisi (`division` kosong) tetap aman memakai jadwal default-nya dan bisa diatur lewat Edit Manual atau Edit Massal "Karyawan terpilih".

### Pintu baru (ESP32 baru dipasang setelah update)
- Saat ESP32 baru pertama kali heartbeat, pintunya terdaftar dengan mode `default`, jadi karyawan memakai jadwal default (aman, tidak ada yang terkunci).
- Di halaman **Pintu & Akses** tersedia tombol **"Salin Jadwal dari Pintu Lain"** (hanya menyalin jadwal Global atau otomatis menduplikasi jadwal khusus pintu asal jika diminta).

### Langkah di server produksi
| Fase | Aksi |
| :--- | :--- |
| 0. Backup & Audit | `cp data/door_access.db data/door_access.backup-$(date +%Y%m%d-%H%M).db`, lalu jalankan script audit (jumlah karyawan, divisi ≠ jadwal, jadwal tanpa jam aktif, daftar `esp_id`) |
| 1. Deploy | Salin kode → `sudo systemctl restart access-control` → migrasi + pengisian jadwal Pintu 1 & 2 otomatis (idempotent) |
| 2. Verifikasi | Tabel karyawan menampilkan kolom Pintu 1 & Pintu 2 terisi, tes tap 1–2 kartu menghasilkan keputusan yang sama seperti sebelum update |
| 3. Buat jadwal per pintu & terapkan | Menu Jadwal (pilih Pintu 1 / Pintu 2) → Edit Jadwal Massal per divisi |
| 4. Pengecualian | Edit manual perorangan |

### Rollback
| Tingkat | Cara |
| :--- | :--- |
| 1 karyawan | Tombol ↺ "Kembalikan ke jadwal divisi" |
| 1 pintu | Tombol "Reset Pintu" → isi ulang dari jadwal default |
| Darurat | Restore file backup Fase 0 |

---

## 5. Tampilan Tabel Karyawan

| Nama | Divisi | UID | **Pintu 1** | **Pintu 2** | Status | Aksi |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| ☐ Budi | DIVISI A | A1B2C3 | DIVISI A - PINTU 1 | DIVISI A - PINTU 2 | Aktif | ✏️ |
| ☐ Rina | DIVISI A | D4E5F6 | DIVISI A - PINTU 1 | ✏️ SUPERVISOR 24 JAM | Aktif | ✏️ |
| ☐ Andi | HRD | — | HRD | ⛔ Tidak ada akses | Belum ada kartu | ✏️ |

- Kolom per pintu dibuat dinamis sesuai jumlah pintu, dengan `table-fixed` dan tanpa scroll horizontal. Jika pintu lebih dari 3, kolom diringkas menjadi badge dengan tooltip.
- Ikon **✏️** artinya jadwal manual; tanpa ikon artinya ikut divisi.
- **Checkbox** per baris + "Pilih semua hasil filter" untuk Edit Massal "karyawan terpilih".
- Filter baru: **"Jadwal Pintu X = …"**, **"Hanya yang manual"**, **"Belum diatur"**.

---

## 6. Perubahan Backend

### 6.1 `database.py`
- Tabel/kolom baru (idempotent) + **seed otomatis** jadwal divisi untuk setiap pintu terdaftar (sekali saja, dicatat di `app_meta`).
- Helper `get_effective_access(db, card, door)` → `(allowed, level, source)` dengan `source` ∈ `admin` / `manual` / `division` / `default`.
- Helper `get_door_schedule_rules(db, access_level, door_id)` → mengambil rule aktif `door_id = ?` terlebih dahulu; jika tidak ada, fallback ke `door_id IS NULL` (Global).
- Helper `validate_level_for_door(db, access_level, door_id)` → memastikan jadwal yang dipilih memang ditautkan ke `door_id` tersebut atau `Global` (tolak `400` jika jadwal milik pintu lain).
- Pembersihan manual saat hapus kartu/pintu (proyek tidak memakai `PRAGMA foreign_keys`). Jika pintu dihapus, jadwal khusus pintu itu juga ikut dibersihkan atau diminta konfirmasi.

### 6.2 `routers/esp.py`
| Fungsi | Perubahan |
| :--- | :--- |
| `_build_whitelist_payload(db, door)` | Kartu disaring dan level diganti jadwal efektif di pintu itu; admin selalu ikut; **jadwal disaring hanya yang berlaku untuk `door.id` (`door_id = door.id` prioritas, fallback `door_id IS NULL`) dan dipakai oleh kartu di pintu itu**; alias `S1..Sn` dipetakan deterministik per pintu |
| `get_whitelist(esp_id)` | Pintu belum terdaftar → whitelist default (jadwal Global, perilaku lama) |
| `handle_heartbeat()` | `whitelist_version` per pintu; pintu baru → daftar dengan mode `default` |
| `handle_tap()` online/offline | Pakai `get_effective_access()` + `get_door_schedule_rules()`, alasan baru `no_door_access`, simpan `door_id` di log |

### 6.3 Endpoint baru & diperbarui (role `owner` / `admin`)
| Method & Path | Fungsi |
| :--- | :--- |
| `GET /api/schedules?door_id=...` *(update)* | Filter jadwal per pintu (`door_id=1`, `door_id=global`, atau semua); sertakan `door_id`, `door_name`, `esp_id`, dan info pemakaian |
| `GET /api/schedules/levels?door_id=...` *(update)* | Daftar nama grup jadwal yang sah untuk pintu tertentu (khusus `door_id` itu + Global) — dipakai dropdown Edit Massal & Edit Karyawan |
| `POST /api/schedules` & `PUT /api/schedules/{id}` *(update)* | Terima `door_id` (`int` atau `null` untuk Global). Validasi `door_id` ada di tabel `doors`. Ubah `door_id` ditolak (`400`) jika jadwal sedang dipakai di pintu lama |
| `POST /api/schedules/{id}/duplicate` | Duplikat 1 grup/baris jadwal ke `door_id` lain dengan cepat |
| `POST /api/access/bulk/preview` | Hitung dampak edit massal (jumlah berubah, manual dipertahankan, admin dilewati) |
| `POST /api/access/bulk` | Terapkan edit massal (validasi tiap jadwal sah untuk pintu tujuannya). Body: `{target: "division"\|"cards", divisions[], card_ids[], doors: [{door_id, mode: "unchanged"\|"level"\|"deny", access_level}], overwrite_manual: bool}` |
| `GET /api/access/matrix` | Ringkasan Divisi × Pintu (jadwal + jumlah karyawan + jumlah manual) |
| `GET` / `PUT /api/cards/{id}/doors` | Lihat/simpan jadwal per pintu 1 karyawan (`400` untuk admin atau jadwal milik pintu lain) |
| `DELETE /api/cards/{id}/doors/{door_id}` | ↺ Kembalikan ke jadwal divisi |
| `POST /api/doors/{id}/copy-from/{src_id}` | Salin aturan divisi dari pintu lain |
| `POST /api/doors/{id}/reset` | Reset pintu |
| `PUT /api/doors/{id}` *(update)* | Field `access_mode` |

### 6.4 Router lain
- `cards.py`: `GET /api/cards` mengembalikan `door_access: [{door_id, door_name, level, allowed, source}]` (1 query batch), filter per jadwal pintu / manual / belum diatur. Tambah karyawan baru otomatis mewarisi jadwal divisinya untuk semua pintu yang sudah diatur.
- `schedules.py`:
  - **Rename jadwal khusus `door_id = X`:** cascade **hanya** ke `schedules`, `division_door_access`, dan `card_door_access` pada `door_id = X` (tidak mengganggu jadwal bernama sama di pintu lain).
  - **Rename jadwal Global (`door_id IS NULL`):** cascade ke `schedules (door_id IS NULL)`, `cards.access_level`, serta aturan pintu yang tidak memiliki jadwal khusus bernama sama.
  - **Hapus jadwal:** ditolak (`400`) jika itu rule terakhir untuk nama tersebut yang masih dipakai aktif di `division_door_access` / `card_door_access` pada pintu terkait.
- `logs.py`: filter pintu + label `no_door_access`, export CSV ikut.

---

## 7. Perubahan Frontend (Tailwind v2.2.19 + Alpine.js + `UIAlert`)

| Halaman | Perubahan |
| :--- | :--- |
| **`schedule.html`** | Form Tambah/Edit punya dropdown **"Pintu / ESP32"** (`Pintu 1 (esp-...)`, `Pintu 2 (esp-...)`, `Semua Pintu (Global)`), tab filter per pintu (`Semua \| Pintu 1 \| Pintu 2 \| Global`), badge pintu di tiap baris jadwal, tombol **"Duplikat ke Pintu Lain"**, dan badge pemakaian |
| **`cards.html`** | Kolom jadwal per pintu, checkbox multi-pilih, modal **Edit Jadwal Massal** (dropdown tiap pintu otomatis tersaring sesuai `door_id` + preview), bagian **Jadwal per Pintu** di modal Edit (tersaring per pintu, terkunci untuk admin), filter baru. Menggantikan "Bulk Level per Divisi" lama |
| **`doors.html` (baru)** "Pintu & Akses" | Daftar pintu + mode akses, **Matriks Divisi × Pintu** (dropdown tiap sel tersaring per pintu), Salin dari Pintu Lain, Reset Pintu |
| **`logs.html`** | Filter pintu, label alasan baru |
| Navbar | Menu "Pintu & Akses" |

---

## 8. Tahapan Pengerjaan

| Fase Dev | Pekerjaan |
| :--- | :--- |
| 1 | Skema (`schedules.door_id`, tabel baru, `app_meta`), seed migrasi, `get_effective_access()`, `get_door_schedule_rules()`, `validate_level_for_door()` + unit test semua jalur prioritas |
| 2 | `esp.py` per pintu (filter jadwal per `door_id` + prioritas spesifik > Global) + tes keputusan tap & batas jadwal ESP32 |
| 3 | Update `schedules.py` (tautan `door_id`, validasi pindah pintu, rename scoped per pintu, duplikat) + endpoint edit massal, per karyawan, matriks, salin/reset |
| 4 | `schedule.html` (pilih ESP32/Pintu + tab filter + duplikat), `cards.html` (kolom per pintu, modal massal, modal edit), `doors.html`, `logs.html` |
| 5 | E2E dengan 2 `esp_id` simulasi |
| 6 | Deploy produksi (Fase 0–4 di bagian 4) |

### Skenario Uji Wajib
1. Setelah migrasi: jadwal lama jadi `Global`, semua karyawan langsung punya jadwal Pintu 1 & 2, keputusan tap **100% sama** seperti sebelum update.
2. Buat jadwal `DIVISI A` (Pintu 1: 08–17) dan `DIVISI A` (Pintu 2: 06–18) — atau nama berbeda → edit massal Divisi A → jam 18:30 Senin: Pintu 1 **DENY**, Pintu 2 **GRANT**.
3. Validasi ketat tautan pintu: mencoba memasang jadwal khusus Pintu 2 ke Pintu 1 → ditolak `400`; dropdown Pintu 1 tidak menampilkan jadwal khusus Pintu 2.
4. Whitelist ESP32 Pintu 1 **hanya** memuat jadwal Pintu 1 / Global yang dipakai di Pintu 1 (tidak tercampur jadwal Pintu 2).
5. Rina punya jadwal manual Pintu 2 → edit massal "Pertahankan" tidak mengubahnya; "Timpa juga" mengubahnya; tombol ↺ mengembalikannya ke jadwal divisi.
6. Karyawan baru Divisi A dari import langsung ikut jadwal Pintu 1 & Pintu 2 divisinya.
7. Admin: GRANT jam 03:00 di semua pintu; jadwal manual admin → `400`; edit massal → admin dilewati.
8. "Tidak ada akses" di Pintu 2 → kartu tidak ada di whitelist Pintu 2, tap → `no_door_access`.
9. Edit di Pintu 1 hanya mengubah `whitelist_version` Pintu 1.
10. Rename jadwal khusus Pintu 1 hanya cascade di Pintu 1; pindah/hapus jadwal yang masih dipakai → ditolak `400`.
11. Tap offline → log tersinkron dengan jadwal & alasan per pintu yang benar.

---

## 9. Keputusan

| # | Pertanyaan | Status |
| :--- | :--- | :--- |
| 1 | Admin semua pintu 24/7 | ✅ Wajib |
| 2 | Edit massal per divisi + beberapa pintu sekaligus + manual perorangan tetap bisa | ✅ Masuk desain |
| 3 | Saat buat jadwal bisa langsung ditautkan ke ESP32/Pintu 1 atau 2 (atau Global) | ✅ Masuk desain |
| 4 | Edit massal: jadwal manual **dipertahankan** secara default (opsi timpa tersedia) | Rekomendasi — mohon konfirmasi |
| 5 | Mode default untuk ESP32 baru: `default` (pakai jadwal default) | Rekomendasi |
| 6 | Jadwal tanpa jam aktif = bebas 24 jam (perilaku sekarang) | Rekomendasi: tetap, beri peringatan ⚠️ di UI |
