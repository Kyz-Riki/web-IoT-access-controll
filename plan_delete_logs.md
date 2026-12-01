# Planning — Fitur Hapus Log Akses (Superadmin & Admin)

**Tujuan:** Memberikan kemampuan menghapus riwayat log akses secara aman dan fleksibel (satuan, terpilih, berdasarkan filter/umur log, maupun bersih total) yang **hanya dapat diakses oleh Superadmin (`owner`) dan Admin (`admin`)**.

> [!NOTE]
> **Dampak sistem:** Tidak ada perubahan skema database (tanpa migrasi DB) dan **tidak ada perubahan pada ESP32**.

---

## 1. Aturan Hak Akses (RBAC)

| Role | Lihat & Export CSV | Hapus Satuan & Terpilih | Bersihkan Log (Filter / Umur / Semua) |
| :--- | :---: | :---: | :---: |
| **Superadmin (`owner`)** | ✅ | ✅ | ✅ |
| **Admin (`admin`)** | ✅ | ✅ | ✅ *(lihat konfirmasi Bagian 6)* |
| **Viewer (`viewer`)** | ✅ | ❌ *(disembunyikan + 403)* | ❌ *(disembunyikan + 403)* |

- Proteksi wajib ditegakkan di **backend** menggunakan `Depends(require_role(['owner', 'admin']))` di [auth.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/auth.py#L47-L55) — bukan hanya menyembunyikan tombol di frontend.

---

## 2. Mode Penghapusan yang Didukung

1. **Hapus Satuan** — tombol ikon tempat sampah (`🗑️`) di tiap baris tabel → konfirmasi `UIAlert.confirm` *(merah/danger)*.
2. **Hapus Terpilih (Checkbox)** — centang beberapa baris (atau *"Pilih semua di halaman ini"*) → klik tombol **`Hapus Terpilih (N)`** di header tabel → konfirmasi `UIAlert.confirm`.
3. **Bersihkan Log (Modal khusus di kanan atas dekat Export CSV):**
   - **Sesuai filter aktif saat ini** *(mengikuti filter pencarian, pintu, status, & rentang tanggal yang sedang dipasang)*.
   - **Lebih lama dari X hari** *(preset cepat: `> 30 hari`, `> 90 hari`, `> 180 hari`, atau input hari custom)*.
   - **Hapus Semua Log** *(proteksi ekstra: wajib mengetik `HAPUS` agar tidak terpencet tidak sengaja)*.

> [!TIP]
> **Pengaman anti salah hapus:**
> - Setiap opsi di modal **Bersihkan Log** langsung menampilkan **preview jumlah baris yang akan dihapus** sebelum tombol eksekusi ditekan.
> - Disediakan tombol pintas **"Export CSV Dulu"** di dalam modal agar admin bisa menyimpan arsip sebelum membersihkan log.

---

## 3. Perubahan Backend

### 3.1 `server/models.py`
Tambahkan 2 model request ringan:
- `LogBulkDeleteRequest`: `ids: list[int]` *(minimal 1 ID)*
- `LogPurgeRequest`:
  - `mode: str` — `"filtered"` | `"older_than_days"` | `"all"`
  - Filter opsional *(untuk `mode="filtered"`)*: `search`, `status`, `date_from`, `date_to`, `door_id`, `door_name`
  - `older_than_days: Optional[int]` *(untuk `mode="older_than_days"`, minimal `1`)*
  - `confirm_text: Optional[str]` *(wajib `"HAPUS"` jika `mode="all"`)*

### 3.2 `server/routers/logs.py`
| Method & Endpoint | Fungsi | Role |
| :--- | :--- | :--- |
| `DELETE /api/logs/{log_id}` | Hapus 1 baris log (`404` jika tidak ditemukan) | `owner`, `admin` |
| `POST /api/logs/delete-bulk` | Hapus banyak log berdasarkan daftar `ids` *(pakai `POST` agar aman melewati Nginx/reverse proxy)* | `owner`, `admin` |
| `POST /api/logs/purge/preview` | Hitung jumlah baris yang akan terhapus untuk `mode` yang dipilih tanpa menghapus | `owner`, `admin` |
| `POST /api/logs/purge` | Eksekusi hapus massal (`filtered` / `older_than_days` / `all`), validasi `confirm_text == "HAPUS"` untuk `all`, cetak catatan audit di log server (`username`, `mode`, `deleted_count`) | `owner`, `admin` |

- Re-use helper `_apply_log_filters()` yang sudah ada di [logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py#L12-L50) sehingga filter yang dilihat admin di tabel **100% identik** dengan baris yang terhapus pada `mode="filtered"`.

---

## 4. Perubahan Frontend (`server/static/logs.html`)

Tetap mematuhi aturan **Tailwind CSS v2.2.19**, **tanpa scroll horizontal (`table-fixed w-full`)**, dan **hanya menggunakan `UIAlert`** *(0 dialog native)*:

1. **Header halaman:**
   - Tambahkan tombol **`Bersihkan Log`** *(berwarna merah lembut, hanya muncul jika `canDeleteLogs()` = `owner` atau `admin`)* di sebelah tombol `Export CSV`.
2. **Header tabel:**
   - Saat ada baris dicentang, muncul bar aksi **`Hapus Terpilih (N)`** + tombol **`Batal pilih`**.
3. **Tabel log:**
   - Khusus `owner` & `admin`: tambah kolom sempit **Checkbox** di kiri (`4%`) dan kolom **Aksi (`🗑️`)** di kanan (`7%`), sambil menyesuaikan persentase kolom lain agar total tetap `100%` tanpa scroll horizontal.
   - Khusus `viewer`: kolom Checkbox & Aksi tidak dirender, tampilan persis seperti sekarang.
   - Otomatis bersihkan `selectedLogIds` saat ganti filter/hapus, dan mundurkan `page` otomatis jika seluruh baris di halaman terakhir habis terhapus.
4. **Modal `Bersihkan Log`:**
   - 3 tab/radio pilihan mode (`Sesuai Filter Aktif`, `Lebih Lama dari X Hari`, `Hapus Semua Log`).
   - Kotak preview otomatis memanggil `/api/logs/purge/preview` (menampilkan jumlah baris tepat).
   - Input verifikasi `Ketik HAPUS` muncul khusus saat memilih mode `Hapus Semua Log`.
   - Tombol pintas `Export CSV Dulu` sebelum eksekusi.

---

## 5. Tahapan & Skenario Uji

| Tahap | Pekerjaan |
| :--- | :--- |
| 1. Backend | Tambah model di `models.py` & 4 endpoint hapus/purge di `routers/logs.py` |
| 2. Frontend | Update `static/logs.html` (checkbox, tombol hapus satuan/terpilih, modal Bersihkan Log) |
| 3. Pengujian | Jalankan `py_compile`, uji E2E HTTP untuk semua role & mode, serta audit CSS Tailwind v2 + JS |

### Skenario Uji Wajib
1. **Proteksi Role (`viewer`):** `DELETE /api/logs/{id}`, `POST /api/logs/delete-bulk`, `POST /api/logs/purge/preview`, dan `POST /api/logs/purge` semuanya mengembalikan **`403 Forbidden`**.
2. **Hapus Satuan (`owner` & `admin`):** log terhapus, ID tak ada → `404`.
3. **Hapus Terpilih (`ids`):** hanya ID yang dipilih yang hilang, log lain utuh.
4. **Purge `filtered`:** kombinasi `door_id` + `status` + `date_from`/`date_to` + `search` → angka preview sama persis dengan jumlah terhapus.
5. **Purge `older_than_days`:** log lebih lama dari `30` hari terhapus, log terbaru tetap aman.
6. **Purge `all`:** tanpa `confirm_text: "HAPUS"` ditolak **`400`**; dengan `"HAPUS"` seluruh log bersih.
7. **Audit UI:** 0 native `alert`/`confirm`/`prompt`, 0 class Tailwind v3, JS seimbang.

---

## 6. Keputusan Singkat Sebelum Eksekusi

| # | Pertanyaan | Rekomendasi |
| :--- | :--- | :--- |
| 1 | Untuk mode **Hapus Semua Log**, apakah **Admin** dan **Superadmin** sama-sama boleh, atau khusus **Superadmin (`owner`)** saja? | Keduanya boleh *(sesuai permintaan awal)* dengan wajib ketik `HAPUS` |
| 2 | Catatan audit penghapusan log: cukup dicetak di log terminal/systemd server (`journalctl`), atau perlu disimpan di tabel DB terpisah? | Cukup di log server (`print` → `journalctl`) agar ringan |
