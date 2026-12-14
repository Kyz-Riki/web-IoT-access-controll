# Panduan Belajar Odoo: Sinkronisasi Log IoT Access Control & Membuat Dashboard Sendiri di Odoo

Panduan ini disusun khusus untuk menghubungkan proyek **IoT RFID Door Access Control (FastAPI + SQLite)** ini dengan **modul custom baru di Odoo**, sehingga kamu bisa membuat dashboard analitik, grafik, pivot table, hingga integrasi HR sendiri di dalam Odoo menggunakan data log dari proyek ini.

---

## 1. Gambaran Besar Arsitektur

```mermaid
flowchart LR
    ESP["ESP32 RFID\n(Pintu 1 & 2)"] -->|HTTP LAN :8000| API["Server FastAPI\n(SQLite access_logs)"]
    API <-->|"Pull Periodik (ir.cron)\nJWT Auth + JSON"| ODOO["Modul Custom Odoo\n(iot_access_dashboard)"]
    ODOO --> DB["PostgreSQL Odoo\n(model iot.access.log)"]
    DB --> UI["Dashboard Odoo\n(List, Graph, Pivot, OWL KPI)"]
```

### Pilihan Cara Sinkronisasi (Mana yang Harus Dipelajari Dulu?)

| Pendekatan | Cara Kerja | Cocok Untuk | Rekomendasi |
| :--- | :--- | :--- | :--- |
| **1. Pull via Scheduled Action (`ir.cron`)** | Odoo memanggil API FastAPI setiap 1–5 menit dan menarik log baru | Stabil, aman, tidak perlu buka endpoint Odoo ke luar, mudah di-debug | ⭐ **Mulai dari sini** |
| **2. Push Real-time (FastAPI → Odoo)** | Saat ada tap di `esp.py`, FastAPI langsung kirim via JSON-RPC/XML-RPC ke Odoo | Jika butuh tampilan live detik itu juga di Odoo | Tahap lanjutan |
| **3. Import CSV Manual** | Export CSV dari halaman `/logs` lalu import lewat menu Import Odoo | Uji desain dashboard Odoo sebelum menulis kode sinkronisasi | Opsional untuk latihan awal |

Panduan ini fokus pada **Cara 1 (Pull via `ir.cron` + tombol "Sync Sekarang")** karena paling standar di dunia kerja Odoo dan paling mudah dipahami.

---

## 2. Pemetaan Data FastAPI → Odoo

Data dari endpoint `GET /api/logs` di [logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py) memiliki struktur berikut dan dipetakan ke model Odoo baru (`iot.access.log`):

| Field FastAPI (`access_logs`) | Contoh Nilai | Field di Odoo (`iot.access.log`) | Tipe Field Odoo | Catatan Penting |
| :--- | :--- | :--- | :--- | :--- |
| `id` | `42` | `external_id` | `fields.Integer` | Wajib `UNIQUE` untuk mencegah duplikasi data |
| `timestamp` | `"2026-12-01 08:15:30"` *(WIB)* | `tap_datetime` | `fields.Datetime` | **WAJIB konversi WIB (UTC+7) → UTC!** |
| `uid` | `"A1 B2 C3 D4"` / `"BUTTON"` / `"REMOTE"` | `card_uid` | `fields.Char` | Index agar pencarian cepat |
| `employee_name` / `card_holder` | `"Budi Santoso"` | `employee_name` | `fields.Char` | Bisa juga dihubungkan opsional ke `hr.employee` |
| `division` | `"FACTORY"` | `division` | `fields.Char` | Bagus untuk *Group By* di Pivot & Graph |
| `access_level` | `"FACTORY - PINTU 1"` | `access_level` | `fields.Char` | Jadwal efektif saat tap terjadi |
| `door_name` | `"Pintu Office"` | `door_name` | `fields.Char` | Untuk filter & perbandingan antar pintu |
| `door_id` | `1` | `external_door_id` | `fields.Integer` | Opsional untuk referensi ID pintu |
| `direction` | `"in"` / `"out"` / `null` | `direction` | `fields.Selection` | Arah tap: `Masuk`, `Keluar`, `Remote` (bila `uid="REMOTE"`), atau `-` |
| `received_at` | `"2026-12-01 08:25:10"` *(WIB)* | `received_datetime` | `fields.Datetime` | Waktu server menerima log (**konversi WIB → UTC**); berguna untuk audit log offline |
| `status` | `"granted"` / `"denied"` | `status` | `fields.Selection` | Dipakai untuk warna baris & rasio KPI |
| `denied_reason` | `"no_door_access"`, `"out_of_schedule"`, dll. | `denied_reason` | `fields.Selection` / `Char` | Alasan penolakan atau metode buka |

> **⚠️ ATURAN EMAS TIMEZONE ODOO (Paling Sering Salah di Pemula):**
> FastAPI menyimpan `timestamp` dalam **WIB (UTC+7)**, sedangkan Odoo **selalu menyimpan `fields.Datetime` dalam UTC** di PostgreSQL lalu otomatis mengonversinya ke zona waktu browser user saat ditampilkan.
> Jika string `"2026-12-01 08:00:00"` (WIB) langsung disimpan tanpa dikurangi 7 jam, Odoo akan menganggapnya `08:00 UTC` dan menampilkannya sebagai **`15:00 WIB`** (+7 jam meleset!).
> **Solusi:** selalu kurangi 7 jam (`- timedelta(hours=7)`) atau gunakan `pytz` / `zoneinfo("Asia/Jakarta")` → `.astimezone(timezone.utc)` sebelum simpan ke Odoo.

---

## 3. Konsep Dasar Odoo yang Wajib Dipahami

Sebelum mulai coding, pahami 6 fondasi modul Odoo ini:

1. **Addon / Module:** 1 folder di dalam direktori `addons/` yang memiliki `__manifest__.py` dan `__init__.py`.
2. **ORM (`models.Model`):** kamu cukup mendefinisikan class Python beserta `fields.*`, Odoo otomatis membuatkan tabel di PostgreSQL saat modul di-install/upgrade.
3. **Views XML (`list`/`tree`, `form`, `search`, `graph`, `pivot`):** tampilan UI Odoo didefinisikan dengan file XML.
   - *Catatan versi:* di **Odoo 16 & 17** tag tabel adalah `<tree>`, sedangkan di **Odoo 18** berubah menjadi `<list>` (dan `view_mode` menjadi `list,graph,pivot,form`). Sesuaikan dengan versi Odoo yang kamu pakai.
4. **Action & Menu (`ir.actions.act_window`, `<menuitem>`):** Action menghubungkan menu di navbar/sidebar Odoo ke Model dan View-nya.
5. **Access Rights (`security/ir.model.access.csv`):** tanpa file izin ini, menu modul **tidak akan muncul** bahkan untuk Administrator!
6. **Scheduled Action (`ir.cron`):** penjadwal bawaan Odoo untuk menjalankan method Python secara berkala di background.

---

## 4. Persiapan Kecil di Sisi Proyek Ini (FastAPI)

### 4.1 Buat Akun Khusus Sinkronisasi
Di dashboard proyek ini → menu **Manajemen Akun (`/users`)**, buat akun khusus untuk Odoo dengan role **`viewer`** (contoh: username `odoo_sync`). Role `viewer` sudah cukup untuk `GET /api/logs`, dan aman karena tidak punya izin edit kartu maupun hapus log.

### 4.2 Sinkronisasi Inkremental via `after_id` (Sudah Aktif di FastAPI)
Endpoint `GET /api/logs` di [logs.py](file:///D:/Folder%20nyampah/ac%20dev/Aplikasi/server/routers/logs.py#L84-L105) **sudah mendukung parameter `after_id`** dengan urutan `ORDER BY id ASC`:

```text
GET /api/logs?after_id=0&per_page=100
GET /api/logs?after_id=42&per_page=100
```

**Kenapa wajib pakai `after_id` (bukan `page` biasa)?**
- Log dari ESP32 yang sempat **offline** dikirim belakangan dengan **jam tap asli** (`timestamp` lebih lama, tetapi `id` lebih besar dari log terakhir).
- Jika Odoo menarik dengan paginasi `page` (urut `timestamp DESC`) lalu berhenti saat `id <= last_synced_id`, log offline yang terselip di halaman bawah akan **terlewat**.
- Dengan `after_id`, server selalu mengembalikan semua log baru dengan `id > last_synced_id` secara berurutan naik — ringan, cepat, dan **tidak pernah kehilangan log offline**!

---

## 5. Lab Praktik Langkah demi Langkah

### Tahap 1 — Menyiapkan Odoo Lokal untuk Belajar (Paling Cepat via Docker)

Buat folder latihan terpisah, misalnya `D:\belajar-odoo\`, dengan struktur:
```text
D:\belajar-odoo\
├── docker-compose.yml
└── custom_addons\
    └── iot_access_dashboard\   <-- modul buatan kita di sini
```

Isi `docker-compose.yml` (contoh **Odoo 17**, paling banyak tutorialnya):
```yaml
services:
  db:
    image: postgres:15
    environment:
      - POSTGRES_DB=postgres
      - POSTGRES_PASSWORD=odoo
      - POSTGRES_USER=odoo
    volumes:
      - odoo-db-data:/var/lib/postgresql/data

  odoo:
    image: odoo:17.0
    depends_on:
      - db
    ports:
      - "8069:8069"
    environment:
      - HOST=db
      - USER=odoo
      - PASSWORD=odoo
    volumes:
      - ./custom_addons:/mnt/extra-addons
    extra_hosts:
      - "host.docker.internal:host-gateway"
    command: odoo --dev=xml

volumes:
  odoo-db-data:
```
Jalankan dengan `docker compose up -d`, lalu buka `http://localhost:8069`.

> **Tips jaringan Docker:** jika FastAPI berjalan di laptop Windows (`localhost:8000`) dan Odoo berjalan di dalam Docker, isi URL server di Odoo dengan **`http://host.docker.internal:8000`** (bukan `http://localhost:8000`). Jika di jaringan LAN kantor, isi IP server Ubuntu seperti `http://192.168.1.10:8000`.

---

### Tahap 2 — Struktur Folder Modul `iot_access_dashboard`

Buat folder dan file berikut di dalam `custom_addons/iot_access_dashboard/`:

```text
iot_access_dashboard/
├── __init__.py
├── __manifest__.py
├── security/
│   └── ir.model.access.csv
├── models/
│   ├── __init__.py
│   ├── access_log.py          # Menyimpan data log dari FastAPI
│   └── sync_config.py         # Konfigurasi koneksi + logika tarik API
├── views/
│   ├── access_log_views.xml   # List, Form, Search, Graph, Pivot (Dashboard)
│   ├── sync_config_views.xml  # Halaman setting & tombol "Sync Sekarang"
│   └── menu_views.xml         # Menu utama di Odoo
└── data/
    └── ir_cron.xml            # Jadwal sinkronisasi otomatis tiap 5 menit
```

---

### Tahap 3 — `__manifest__.py` dan `__init__.py`

**`iot_access_dashboard/__init__.py`:**
```python
from . import models
```

**`iot_access_dashboard/models/__init__.py`:**
```python
from . import access_log
from . import sync_config
```

**`iot_access_dashboard/__manifest__.py`:**
```python
{
    "name": "IoT Access Control Dashboard",
    "version": "17.0.1.0.0",
    "summary": "Sinkronisasi log RFID ESP32 dari FastAPI & Dashboard Analitik di Odoo",
    "category": "Human Resources/Attendances",
    "author": "Internal Dev",
    "depends": ["base", "hr"],  # 'hr' opsional jika ingin mencocokkan nama dengan hr.employee
    "data": [
        "security/ir.model.access.csv",
        "views/access_log_views.xml",
        "views/sync_config_views.xml",
        "views/menu_views.xml",
        "data/ir_cron.xml",
    ],
    "installable": True,
    "application": True,
    "license": "LGPL-3",
}
```

---

### Tahap 4 — Membuat Model Data & Mesin Sinkronisasi

#### 4.1 `models/access_log.py`
```python
from odoo import api, fields, models


class IoTAccessLog(models.Model):
    _name = "iot.access.log"
    _description = "Log Akses Pintu RFID IoT"
    _order = "tap_datetime desc, external_id desc"

    external_id = fields.Integer(string="ID Log Server", required=True, index=True)
    tap_datetime = fields.Datetime(string="Waktu Tap", required=True, index=True)
    received_datetime = fields.Datetime(string="Diterima Server")
    tap_date = fields.Date(string="Tanggal", compute="_compute_tap_date", store=True, index=True)

    card_uid = fields.Char(string="UID Kartu", required=True, index=True)
    employee_name = fields.Char(string="Nama Karyawan", index=True)
    employee_id = fields.Many2one("hr.employee", string="Karyawan Odoo", ondelete="set null")
    division = fields.Char(string="Divisi", index=True)
    access_level = fields.Char(string="Jadwal / Level")

    door_name = fields.Char(string="Pintu", required=True, index=True)
    external_door_id = fields.Integer(string="ID Pintu Server")
    direction = fields.Selection(
        [
            ("in", "Masuk"),
            ("out", "Keluar"),
            ("remote", "Remote"),
            ("unknown", "-"),
        ],
        string="Arah",
        default="unknown",
        index=True,
    )

    status = fields.Selection(
        [("granted", "Granted"), ("denied", "Denied")],
        string="Status",
        required=True,
        index=True,
    )
    denied_reason = fields.Selection(
        [
            ("no_door_access", "Tidak Punya Akses Pintu"),
            ("out_of_schedule", "Di Luar Jadwal"),
            ("blocked", "Kartu Diblokir"),
            ("unregistered", "Kartu Tidak Terdaftar"),
            ("remote_unlock", "Remote Web"),
            ("manual_unlock", "Tombol Keluar"),
            ("other", "Lainnya"),
        ],
        string="Keterangan",
    )
    raw_reason = fields.Char(string="Alasan Mentah")

    # Mencegah log yang sama masuk dua kali
    _sql_constraints = [
        ("external_id_unique", "unique(external_id)", "ID Log Server sudah tersinkronisasi!"),
    ]

    @api.depends("tap_datetime")
    def _compute_tap_date(self):
        for rec in self:
            if rec.tap_datetime:
                # Konversi ke tanggal lokal user (WIB) agar rekap harian akurat
                local_dt = fields.Datetime.context_timestamp(rec, rec.tap_datetime)
                rec.tap_date = local_dt.date()
            else:
                rec.tap_date = False
```

#### 4.2 `models/sync_config.py`
File ini menangani:
1. Login JWT ke `POST /api/auth/login`.
2. Tarik log inkremental dari `GET /api/logs?after_id=...` (urut `id ASC` sehingga log offline yang di-backdate tidak pernah terlewat).
3. Konversi waktu **WIB → UTC** untuk `timestamp` maupun `received_at`, serta pemetaan arah `direction` (`in` / `out` / `remote` / `unknown`).
4. Pencocokan opsional nama karyawan ke `hr.employee`.
5. Tombol **Tes Koneksi** dan **Sync Sekarang**, serta method `cron_sync_logs()` untuk cron otomatis.

```python
import logging
from datetime import datetime, timedelta
import requests
from odoo import fields, models
from odoo.exceptions import UserError

_logger = logging.getLogger(__name__)

KNOWN_REASONS = {
    "no_door_access",
    "out_of_schedule",
    "blocked",
    "unregistered",
    "remote_unlock",
    "manual_unlock",
}


class IoTSyncConfig(models.Model):
    _name = "iot.sync.config"
    _description = "Konfigurasi Sinkronisasi Server IoT Access Control"

    name = fields.Char(string="Nama Koneksi", default="Server Utama Access Control", required=True)
    server_url = fields.Char(
        string="URL Server FastAPI",
        default="http://host.docker.internal:8000",
        required=True,
        help="Contoh: http://192.168.1.10:8000 (tanpa garis miring di akhir)",
    )
    username = fields.Char(string="Username API", required=True, help="Gunakan akun khusus role viewer")
    password = fields.Char(string="Password API", required=True)
    active = fields.Boolean(default=True)

    last_synced_id = fields.Integer(string="ID Log Terakhir Tersinkron", default=0, readonly=True)
    last_sync_at = fields.Datetime(string="Sinkronisasi Terakhir", readonly=True)
    last_sync_message = fields.Char(string="Status Terakhir", readonly=True)

    def _get_jwt_token(self):
        """Login ke FastAPI untuk mendapatkan Bearer token JWT."""
        self.ensure_one()
        base_url = (self.server_url or "").rstrip("/")
        try:
            resp = requests.post(
                f"{base_url}/api/auth/login",
                json={"username": self.username, "password": self.password},
                timeout=10,
            )
        except requests.RequestException as e:
            raise UserError(f"Tidak dapat terhubung ke server FastAPI ({base_url}): {e}")

        if resp.status_code != 200:
            raise UserError(f"Login API gagal (HTTP {resp.status_code}): {resp.text}")

        token = resp.json().get("access_token")
        if not token:
            raise UserError("Server tidak mengembalikan access_token.")
        return token

    def action_test_connection(self):
        """Tombol UI: uji login & cek jumlah log di server FastAPI."""
        self.ensure_one()
        token = self._get_jwt_token()
        base_url = self.server_url.rstrip("/")
        resp = requests.get(
            f"{base_url}/api/logs/count",
            headers={"Authorization": f"Bearer {token}"},
            timeout=10,
        )
        resp.raise_for_status()
        total = resp.json().get("total", 0)
        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Koneksi Berhasil",
                "message": f"Terhubung ke {base_url}. Total log tersedia: {total} baris.",
                "type": "success",
                "sticky": False,
            },
        }

    def _parse_wib_to_utc(self, ts_str):
        """Konversi timestamp WIB (UTC+7) dari FastAPI ke UTC Naive untuk Odoo Datetime."""
        if not ts_str:
            return fields.Datetime.now()
        clean = ts_str.replace("T", " ")[:19]
        dt_wib = datetime.strptime(clean, "%Y-%m-%d %H:%M:%S")
        return dt_wib - timedelta(hours=7)

    def action_sync_now(self):
        """Tarik log baru dari FastAPI ke model iot.access.log (anti duplikat)."""
        self.ensure_one()
        token = self._get_jwt_token()
        base_url = self.server_url.rstrip("/")
        headers = {"Authorization": f"Bearer {token}"}

        LogModel = self.env["iot.access.log"]
        EmpModel = self.env["hr.employee"]

        # Cache peta nama karyawan -> employee_id untuk pencocokan cepat
        emp_map = {
            (e.name or "").strip().lower(): e.id
            for e in EmpModel.search([])
            if e.name
        }

        # Ambil ID yang sudah ada di Odoo untuk skip cepat
        existing_ids = set(LogModel.search([]).mapped("external_id"))

        per_page = 100
        created_count = 0
        cursor_id = self.last_synced_id or 0
        max_id = cursor_id

        while True:
            resp = requests.get(
                f"{base_url}/api/logs",
                params={"after_id": cursor_id, "per_page": per_page},
                headers=headers,
                timeout=15,
            )
            resp.raise_for_status()
            rows = resp.json()
            if not rows:
                break

            vals_list = []
            for r in rows:
                ext_id = r["id"]
                if ext_id > cursor_id:
                    cursor_id = ext_id
                if ext_id > max_id:
                    max_id = ext_id
                if ext_id in existing_ids:
                    continue

                raw_reason = (r.get("denied_reason") or "").strip().lower()
                mapped_reason = raw_reason if raw_reason in KNOWN_REASONS else ("other" if raw_reason else False)
                holder = r.get("employee_name") or r.get("card_holder") or "Unknown"

                raw_dir = (r.get("direction") or "").strip().lower()
                if raw_dir in ("in", "out"):
                    mapped_dir = raw_dir
                elif (r.get("uid") or "").upper() == "REMOTE" or raw_reason == "remote_unlock":
                    mapped_dir = "remote"
                else:
                    mapped_dir = "unknown"

                vals_list.append({
                    "external_id": ext_id,
                    "tap_datetime": self._parse_wib_to_utc(r.get("timestamp")),
                    "received_datetime": self._parse_wib_to_utc(r.get("received_at") or r.get("timestamp")),
                    "card_uid": r.get("uid") or "-",
                    "employee_name": holder,
                    "employee_id": emp_map.get(holder.strip().lower(), False),
                    "division": r.get("division") or "Tanpa Divisi",
                    "access_level": r.get("access_level") or "-",
                    "door_name": r.get("door_name") or "Pintu Utama",
                    "external_door_id": r.get("door_id") or 0,
                    "direction": mapped_dir,
                    "status": r.get("status") if r.get("status") in ("granted", "denied") else "denied",
                    "denied_reason": mapped_reason,
                    "raw_reason": r.get("denied_reason") or "",
                })
                existing_ids.add(ext_id)

            if vals_list:
                LogModel.create(vals_list)
                created_count += len(vals_list)

            if len(rows) < per_page:
                break

        self.write({
            "last_synced_id": max_id,
            "last_sync_at": fields.Datetime.now(),
            "last_sync_message": f"Sukses: +{created_count} log baru (max ID #{max_id})",
        })
        _logger.info("[IoT Sync] %s: +%s log baru (max ID #%s)", self.name, created_count, max_id)

        return {
            "type": "ir.actions.client",
            "tag": "display_notification",
            "params": {
                "title": "Sinkronisasi Selesai",
                "message": f"{created_count} log baru berhasil masuk ke Odoo.",
                "type": "success",
                "sticky": False,
            },
        }

    def cron_sync_logs(self):
        """Dipanggil otomatis oleh Scheduled Action (ir.cron)."""
        for cfg in self.search([("active", "=", True)]):
            try:
                cfg.action_sync_now()
            except Exception as e:
                _logger.exception("[IoT Sync] Gagal sync '%s': %s", cfg.name, e)
                cfg.write({"last_sync_message": f"Error: {str(e)[:200]}"})
```

---

### Tahap 5 — Hak Akses (`security/ir.model.access.csv`)

```csv
id,name,model_id:id,group_id:id,perm_read,perm_write,perm_create,perm_unlink
access_iot_log_user,iot.access.log.user,model_iot_access_log,base.group_user,1,0,0,0
access_iot_log_admin,iot.access.log.admin,model_iot_access_log,base.group_system,1,1,1,1
access_iot_sync_admin,iot.sync.config.admin,model_iot_sync_config,base.group_system,1,1,1,1
```
- User biasa (`base.group_user`): hanya bisa melihat dashboard & log.
- Administrator Odoo (`base.group_system`): bisa mengubah konfigurasi sync & menghapus log.

---

### Tahap 6 — Membuat Tampilan & Dashboard di Odoo (`views/`)

#### 6.1 `views/access_log_views.xml` (List + Search + Graph + Pivot)
*(Catatan: jika memakai **Odoo 18**, ganti tag `<tree` menjadi `<list` dan `view_mode` menjadi `graph,pivot,list,form`.)*

```xml
<odoo>
    <!-- 1. Tampilan Tabel Log (berwarna otomatis hijau/merah) -->
    <record id="view_iot_access_log_tree" model="ir.ui.view">
        <field name="name">iot.access.log.tree</field>
        <field name="model">iot.access.log</field>
        <field name="arch" type="xml">
            <tree string="Log Akses Pintu" create="false" edit="false"
                  decoration-success="status == 'granted'"
                  decoration-danger="status == 'denied'">
                <field name="tap_datetime"/>
                <field name="received_datetime" optional="hide"/>
                <field name="card_uid"/>
                <field name="employee_name"/>
                <field name="division"/>
                <field name="door_name"/>
                <field name="direction" widget="badge"
                       decoration-success="direction == 'in'"
                       decoration-warning="direction == 'out'"
                       decoration-info="direction == 'remote'"/>
                <field name="access_level"/>
                <field name="status" widget="badge"
                       decoration-success="status == 'granted'"
                       decoration-danger="status == 'denied'"/>
                <field name="denied_reason"/>
            </tree>
        </field>
    </record>

    <!-- 2. Filter & Group By (Inti eksplorasi data) -->
    <record id="view_iot_access_log_search" model="ir.ui.view">
        <field name="name">iot.access.log.search</field>
        <field name="model">iot.access.log</field>
        <field name="arch" type="xml">
            <search string="Cari Log Akses">
                <field name="employee_name"/>
                <field name="division"/>
                <field name="card_uid"/>
                <field name="door_name"/>

                <filter name="today" string="Hari Ini"
                        domain="[('tap_date', '=', context_today().strftime('%Y-%m-%d'))]"/>
                <separator/>
                <filter name="dir_in" string="Masuk (IN)" domain="[('direction', '=', 'in')]"/>
                <filter name="dir_out" string="Keluar (OUT)" domain="[('direction', '=', 'out')]"/>
                <filter name="dir_remote" string="Remote Web" domain="[('direction', '=', 'remote')]"/>
                <separator/>
                <filter name="granted" string="Granted (Berhasil)" domain="[('status', '=', 'granted')]"/>
                <filter name="denied" string="Denied (Ditolak)" domain="[('status', '=', 'denied')]"/>
                <filter name="no_door" string="Tidak Punya Akses Pintu" domain="[('denied_reason', '=', 'no_door_access')]"/>

                <group expand="0" string="Kelompokkan Berdasarkan">
                    <filter name="grp_direction" string="Arah" context="{'group_by': 'direction'}"/>
                    <filter name="grp_door" string="Pintu" context="{'group_by': 'door_name'}"/>
                    <filter name="grp_div" string="Divisi" context="{'group_by': 'division'}"/>
                    <filter name="grp_status" string="Status" context="{'group_by': 'status'}"/>
                    <filter name="grp_date" string="Tanggal" context="{'group_by': 'tap_date:day'}"/>
                    <filter name="grp_emp" string="Karyawan" context="{'group_by': 'employee_name'}"/>
                </group>
            </search>
        </field>
    </record>

    <!-- 3. Grafik Dashboard (Bar Chart per Pintu & Status) -->
    <record id="view_iot_access_log_graph" model="ir.ui.view">
        <field name="name">iot.access.log.graph</field>
        <field name="model">iot.access.log</field>
        <field name="arch" type="xml">
            <graph string="Statistik Akses Pintu" type="bar" stacked="True">
                <field name="door_name" type="row"/>
                <field name="status" type="col"/>
            </graph>
        </field>
    </record>

    <!-- 4. Pivot Table Analitik (Divisi x Pintu x Status — bisa export Excel!) -->
    <record id="view_iot_access_log_pivot" model="ir.ui.view">
        <field name="name">iot.access.log.pivot</field>
        <field name="model">iot.access.log</field>
        <field name="arch" type="xml">
            <pivot string="Rekap Akses per Divisi &amp; Pintu">
                <field name="division" type="row"/>
                <field name="door_name" type="col"/>
                <field name="status" type="col"/>
            </pivot>
        </field>
    </record>

    <!-- Action: Halaman Dashboard (langsung terbuka di Graph, bisa switch ke Pivot/List) -->
    <record id="action_iot_access_dashboard" model="ir.actions.act_window">
        <field name="name">Dashboard Akses Pintu</field>
        <field name="res_model">iot.access.log</field>
        <field name="view_mode">graph,pivot,tree,form</field>
        <field name="context">{'search_default_today': 1}</field>
    </record>

    <!-- Action: Halaman Daftar Log Lengkap -->
    <record id="action_iot_access_logs" model="ir.actions.act_window">
        <field name="name">Riwayat Log Akses</field>
        <field name="res_model">iot.access.log</field>
        <field name="view_mode">tree,pivot,graph,form</field>
    </record>
</odoo>
```

#### 6.2 `views/sync_config_views.xml`
```xml
<odoo>
    <record id="view_iot_sync_config_form" model="ir.ui.view">
        <field name="name">iot.sync.config.form</field>
        <field name="model">iot.sync.config</field>
        <field name="arch" type="xml">
            <form string="Konfigurasi Sinkronisasi IoT">
                <header>
                    <button name="action_test_connection" type="object" string="Tes Koneksi" class="btn-secondary"/>
                    <button name="action_sync_now" type="object" string="Sync Sekarang" class="btn-primary"/>
                </header>
                <sheet>
                    <group>
                        <group string="Koneksi Server FastAPI">
                            <field name="name"/>
                            <field name="server_url"/>
                            <field name="username"/>
                            <field name="password" password="True"/>
                            <field name="active"/>
                        </group>
                        <group string="Status Sinkronisasi">
                            <field name="last_synced_id"/>
                            <field name="last_sync_at"/>
                            <field name="last_sync_message"/>
                        </group>
                    </group>
                </sheet>
            </form>
        </field>
    </record>

    <record id="action_iot_sync_config" model="ir.actions.act_window">
        <field name="name">Konfigurasi Sinkronisasi</field>
        <field name="res_model">iot.sync.config</field>
        <field name="view_mode">tree,form</field>
    </record>
</odoo>
```

#### 6.3 `views/menu_views.xml`
```xml
<odoo>
    <menuitem id="menu_iot_access_root" name="IoT Access Control" sequence="50"/>
    <menuitem id="menu_iot_access_dashboard" name="Dashboard" parent="menu_iot_access_root" action="action_iot_access_dashboard" sequence="10"/>
    <menuitem id="menu_iot_access_logs" name="Riwayat Log" parent="menu_iot_access_root" action="action_iot_access_logs" sequence="20"/>
    <menuitem id="menu_iot_sync_config" name="Konfigurasi Sync" parent="menu_iot_access_root" action="action_iot_sync_config" sequence="90" groups="base.group_system"/>
</odoo>
```

---

### Tahap 7 — Otomatisasi Cron (`data/ir_cron.xml`)

```xml
<odoo>
    <record id="ir_cron_sync_iot_access_logs" model="ir.cron">
        <field name="name">IoT Access: Sinkronisasi Log RFID dari FastAPI</field>
        <field name="model_id" ref="model_iot_sync_config"/>
        <field name="state">code</field>
        <field name="code">model.cron_sync_logs()</field>
        <field name="interval_number">5</field>
        <field name="interval_type">minutes</field>
        <field name="numbercall">-1</field>
        <field name="active" eval="True"/>
    </record>
</odoo>
```
*(Catatan Odoo 18: field `numbercall` sudah dihapus di Odoo 18, cukup hapus baris `<field name="numbercall">-1</field>` jika kamu memakai Odoo 18.)*

---

### Tahap 8 — Install & Uji Coba di Odoo

1. Nyalakan FastAPI di laptop (`uvicorn main:app --host 0.0.0.0 --port 8000`) — pastikan 65 log dummy lokal sudah ada.
2. Buka Odoo (`http://localhost:8069`) → masuk **Settings** → aktifkan **Developer Mode** (di paling bawah).
3. Masuk menu **Apps** → klik **Update Apps List** → cari **`IoT Access Control Dashboard`** → klik **Install**.
4. Buka menu **IoT Access Control → Konfigurasi Sync** → klik **New**:
   - **URL Server FastAPI:** `http://host.docker.internal:8000` *(atau IP LAN server Ubuntu)*
   - **Username / Password:** akun `viewer` dari FastAPI
   - Simpan → klik **Tes Koneksi** → klik **Sync Sekarang**!
5. Buka **IoT Access Control → Dashboard**:
   - Coba ganti mode tampilan di pojok kanan atas: **Graph (Bar/Line/Pie)** ↔ **Pivot Table** ↔ **List**.
   - Coba filter **Hari Ini**, **Granted**, **Denied**, atau **Group By Pintu / Divisi**.

---

## 6. Naik Kelas: Membuat Custom KPI Dashboard dengan OWL (Tahap Berikutnya)

Setelah Tahap 1–8 lancar, jika kamu ingin membuat 1 halaman **Custom Dashboard** ala dashboard web ini (ada 4 kartu KPI angka besar: *Total Tap Hari Ini*, *Granted*, *Denied*, *Top Pintu* + tabel 10 tap terakhir + chart dalam 1 layar):

1. Buat endpoint ringkasan di Python (`@api.model def get_dashboard_summary(self): ...`) menggunakan `self.read_group(...)` dan `self.search_count(...)`.
2. Buat komponen frontend **OWL** (`static/src/components/dashboard.js` & `dashboard.xml`) yang memanggil `useService("orm").call("iot.access.log", "get_dashboard_summary", [])`.
3. Daftarkan di `__manifest__.py` di bawah `"assets": {"web.assets_backend": [...]}` dan buat `ir.actions.client` dengan `tag: "iot_access_dashboard.main"`.

*(Pelajari dulu XML Graph + Pivot + Search di Tahap 6; 80% kebutuhan pelaporan manajemen di Odoo biasanya sudah terpenuhi tanpa perlu menulis JavaScript OWL!)*

---

## 7. Ide Pengembangan Lanjutan (Roadmap Belajar Berikutnya)

| Level | Topik yang Dipelajari | Contoh Implementasi |
| :--- | :--- | :--- |
| **Menengah 1** | **Monitoring & Alerting Sync** | `after_id` sudah aktif di FastAPI & dipakai di Tahap 4.2; kembangkan dengan notifikasi gagal sync atau rekap selisih `received_datetime - tap_datetime` (deteksi pintu sering offline) |
| **Menengah 2** | **Sinkronisasi Master Karyawan** | Sinkronkan tabel `cards` ↔ `hr.employee` (matching otomatis lewat nama/email atau field custom `x_rfid_uid`) |
| **Menengah 3** | **Integrasi Absensi (`hr.attendance`)** | Tap `granted` dengan `direction = 'in'` pertama hari itu → otomatis isi `check_in`, tap `granted` dengan `direction = 'out'` terakhir hari itu → isi `check_out` |
| **Lanjutan** | **Custom OWL Dashboard + Chart.js** | 1 layar KPI cards + live auto-refresh timer + filter tanggal interaktif di Odoo |

---

## 8. Troubleshooting Umum Pemula Odoo

| Masalah | Penyebab | Solusi |
| :--- | :--- | :--- |
| Menu **IoT Access Control** tidak muncul setelah install | Lupa file `security/ir.model.access.csv` atau salah nama `model_id:id` | Pastikan format `model_iot_access_log` (titik jadi underscore), lalu upgrade modul |
| Jam tap di Odoo beda **+7 jam** dari log FastAPI | Timestamp WIB disimpan mentah tanpa diubah ke UTC | Pastikan `_parse_wib_to_utc()` mengurangi 7 jam sebelum `create()` |
| `ConnectionRefusedError` saat Odoo di Docker panggil `localhost:8000` | `localhost` di dalam container menunjuk container Odoo sendiri | Gunakan `http://host.docker.internal:8000` dan jalankan uvicorn dengan `--host 0.0.0.0` |
| Error `Invalid view` saat install di Odoo 18 | Tag `<tree>` dan field `numbercall` pada `ir.cron` dihapus di Odoo 18 | Ganti `<tree>` → `<list>`, `view_mode` → `list,...`, dan hapus `<field name="numbercall">` |
| Perubahan XML tidak langsung berubah saat refresh | Cache view Odoo di database | Jalankan upgrade modul: menu Apps → cari modul → klik **Upgrade** (atau CLI `-u iot_access_dashboard`) |
| Data terduplikasi saat klik Sync dua kali | Tidak ada cek `external_id` | Sudah dicegah ganda: pengecekan `existing_ids` di Python + `_sql_constraints` UNIQUE di PostgreSQL |
| Log offline tidak ikut masuk ke Odoo | Masih pakai paginasi `page` (`timestamp DESC`) yang berhenti di `id <= last_synced_id` | Gunakan parameter `after_id` (`ORDER BY id ASC`) seperti di Tahap 4.2 agar log offline yang di-backdate tetap ditarik |
