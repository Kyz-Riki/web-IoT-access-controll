from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime

# ============================================
#  Card & Employee Models
# ============================================

class CardCreate(BaseModel):
    uid: Optional[str] = Field(None, description="UID kartu RFID (hex), boleh kosong jika tambah karyawan tanpa kartu dulu", examples=["A3 B2 C1 D0"])
    card_holder: Optional[str] = Field(None, description="Nama karyawan (backward-compatible alias)", examples=["Budi Santoso"])
    employee_name: Optional[str] = Field(None, description="Nama karyawan", examples=["Budi Santoso"])
    division: Optional[str] = Field(None, description="Divisi / departemen karyawan", examples=["Engineering"])
    access_level: str = Field(..., description="Level akses", examples=["admin", "Engineering", "Produksi"])

class CardUpdate(BaseModel):
    uid: Optional[str] = None
    card_holder: Optional[str] = None
    employee_name: Optional[str] = None
    division: Optional[str] = None
    access_level: Optional[str] = None
    is_active: Optional[bool] = None

class CardDoorAccessInfo(BaseModel):
    door_id: int
    door_name: str
    esp_id: Optional[str] = None
    allowed: bool
    access_level: Optional[str] = None
    source: str = "default"  # "admin" | "manual" | "division" | "default" | "restricted"
    reason: Optional[str] = None
    blocked_by_schedule_door: bool = False
    unscheduled_warning: bool = False
    is_admin_locked: bool = False
    door_mode: str = "default"

class CardDoorOverrideItem(BaseModel):
    door_id: int
    mode: str = Field(..., description="'inherit' (hapus manual), 'level' (pasang jadwal), atau 'deny' (blokir di pintu ini)")
    access_level: Optional[str] = None

class CardDoorAccessUpdateRequest(BaseModel):
    doors: list[CardDoorOverrideItem]

class CardResponse(BaseModel):
    id: int
    uid: Optional[str] = None
    card_holder: str
    employee_name: str
    division: Optional[str] = None
    access_level: str
    is_active: bool
    created_at: str
    updated_at: str
    door_access: list[CardDoorAccessInfo] = []

class CardImportItem(BaseModel):
    employee_name: str = Field(..., description="Nama karyawan")
    division: Optional[str] = Field(None, description="Divisi karyawan")
    access_level: str = Field(..., description="Level akses / jadwal")

class CardImportCommitRequest(BaseModel):
    items: list[CardImportItem]

class CardImportResult(BaseModel):
    imported: int
    skipped_duplicate: int
    skipped_invalid: int
    errors: list[str] = []

class BulkLevelUpdate(BaseModel):
    division: str = Field(..., description="Nama divisi (atau '__NONE__' untuk tanpa divisi)")
    access_level: str = Field(..., description="Level akses baru")

# ============================================
#  Schedule Models
# ============================================

class ScheduleDoorBrief(BaseModel):
    id: int
    name: str
    esp_id: Optional[str] = None

class ScheduleCreate(BaseModel):
    access_level: str = Field(..., examples=["level_1"])
    days: str = Field(..., description="Hari (comma separated)", examples=["mon,tue,wed,thu,fri"])
    time_start: str = Field(..., description="Jam mulai", examples=["07:00"])
    time_end: str = Field(..., description="Jam selesai", examples=["18:00"])
    door_scope: str = Field(default="all", description="'all' (Semua Pintu) atau 'selected' (Pintu Tertentu)")
    door_ids: list[int] = Field(default_factory=list, description="Daftar ID pintu jika door_scope='selected'")

class ScheduleUpdate(BaseModel):
    access_level: Optional[str] = None
    days: Optional[str] = None
    time_start: Optional[str] = None
    time_end: Optional[str] = None
    is_active: Optional[bool] = None
    door_scope: Optional[str] = None
    door_ids: Optional[list[int]] = None
    force_unlink: bool = False

class ScheduleDuplicateRequest(BaseModel):
    access_level: Optional[str] = None
    door_scope: str = Field(default="selected", description="'all' atau 'selected'")
    door_ids: list[int] = Field(default_factory=list)

class ScheduleResponse(BaseModel):
    id: int
    access_level: str
    days: str
    time_start: str
    time_end: str
    is_active: bool
    door_scope: str = "all"
    door_ids: list[int] = []
    doors: list[ScheduleDoorBrief] = []
    affected_cards_count: int = 0
    explicit_usage_summary: Optional[str] = None
    created_at: str
    updated_at: str

# ============================================
#  ESP32 Models (request dari hardware)
# ============================================

class EspTapRequest(BaseModel):
    esp_id: str
    uid: str
    door_name: str = "Pintu Utama"
    # Arah tap: "in" | "out" | None (None = firmware lama -> ditentukan server)
    direction: Optional[str] = None
    # Waktu & idempotensi untuk log offline (validated_locally=True)
    tapped_at: Optional[int] = None   # epoch UTC saat tap
    age_sec: Optional[int] = None     # umur event dalam detik (cadangan jika jam ESP belum valid)
    event_id: Optional[str] = None    # ID unik event untuk mencegah duplikat saat retry
    # Jika validasi sudah dilakukan di ESP (offline mode)
    validated_locally: bool = False
    status: Optional[str] = None       # "granted" / "denied"
    reason: Optional[str] = None
    access_level: Optional[str] = None

class EspTapResponse(BaseModel):
    action: str  # "grant" atau "deny"
    reason: str = ""
    card_holder: str = ""

class EspHeartbeatRequest(BaseModel):
    esp_id: str
    door_name: str = "Pintu Utama"
    door_state: str = "locked"
    uptime: int = 0
    wifi_rssi: int = 0
    mac_address: Optional[str] = None
    ip_address: Optional[str] = None
    free_heap: Optional[int] = None
    max_alloc_heap: Optional[int] = None
    exit_reader: Optional[bool] = None
    reader_out_idle_s: Optional[int] = None
    # Diagnostik sinyal Wiegand jarak jauh (tanpa Serial Monitor)
    pulse_in_us: Optional[int] = None
    rej_in: Optional[int] = None
    bad_in: Optional[int] = None
    pulse_out_us: Optional[int] = None
    rej_out: Optional[int] = None
    bad_out: Optional[int] = None

class EspDoorStatusRequest(BaseModel):
    esp_id: str
    state: str  # "locked" / "unlocked"

# ============================================
#  Access Log Models
# ============================================

class AccessLogResponse(BaseModel):
    id: int
    uid: str
    card_holder: Optional[str]
    employee_name: Optional[str] = None
    division: Optional[str] = None
    access_level: Optional[str]
    status: str
    denied_reason: Optional[str]
    door_name: str
    door_id: Optional[int] = None
    direction: Optional[str] = None
    timestamp: str
    received_at: Optional[str] = None

class LogBulkDeleteRequest(BaseModel):
    ids: list[int] = Field(..., description="Daftar ID log yang akan dihapus")

class LogPurgeRequest(BaseModel):
    mode: str = Field(..., description="'filtered' | 'older_than_days' | 'all'")
    search: Optional[str] = None
    status: Optional[str] = None
    direction: Optional[str] = None
    date_from: Optional[str] = None
    date_to: Optional[str] = None
    door_id: Optional[int] = None
    door_name: Optional[str] = None
    older_than_days: Optional[int] = None
    confirm_text: Optional[str] = None

# ============================================
#  Door Models
# ============================================

class DoorUpdate(BaseModel):
    name: Optional[str] = Field(None, description="Nama baru pintu", examples=["Pintu Lobby"])
    access_mode: Optional[str] = Field(None, description="Mode akses pintu: 'default' atau 'restricted'")

class DoorResponse(BaseModel):
    id: int
    name: str
    esp_id: Optional[str]
    mac_address: Optional[str] = None
    ip_address: Optional[str] = None
    current_state: str
    access_mode: str = "default"
    is_online: bool
    wifi_rssi: Optional[int]
    uptime: Optional[int]
    free_heap: Optional[int] = None
    max_alloc_heap: Optional[int] = None
    exit_reader: Optional[bool] = None
    reader_out_idle_s: Optional[int] = None
    last_heartbeat: Optional[str]
    last_activity: Optional[str]
    allowed_cards_count: int = 0
    division_rules_count: int = 0
    manual_overrides_count: int = 0

# ============================================
#  Multi-Door Bulk Access & Matrix Models
# ============================================

class BulkDoorAction(BaseModel):
    door_id: int
    mode: str = Field(..., description="'unchanged' | 'level' | 'deny' | 'reset'")
    access_level: Optional[str] = None

class BulkAccessRequest(BaseModel):
    target: str = Field(..., description="'division' atau 'cards'")
    divisions: list[str] = Field(default_factory=list)
    card_ids: list[int] = Field(default_factory=list)
    doors: list[BulkDoorAction] = Field(default_factory=list)
    overwrite_manual: bool = False

class CopyDoorAccessRequest(BaseModel):
    copy_schedules: bool = Field(default=False, description="Ikut menautkan jadwal khusus pintu asal ke pintu tujuan")

# ============================================
#  Dashboard Models
# ============================================

class DashboardStats(BaseModel):
    total_taps_today: int = 0
    granted_today: int = 0
    denied_today: int = 0
    entries_today: int = 0
    exits_today: int = 0
    total_cards: int = 0
    active_cards: int = 0

# ============================================
#  Auth & User Models
# ============================================

class UserLogin(BaseModel):
    username: str = Field(..., examples=["admin"])
    password: str = Field(..., examples=["admin123"])

class UserCreate(BaseModel):
    username: str = Field(..., examples=["satpam1"])
    password: str = Field(..., examples=["rahasia123"])
    full_name: str = Field(..., examples=["Pak Satpam"])
    role: str = Field(default="viewer", examples=["viewer", "admin", "owner"])

class UserUpdate(BaseModel):
    full_name: Optional[str] = None
    role: Optional[str] = None
    is_active: Optional[bool] = None
    password: Optional[str] = None

class UserResponse(BaseModel):
    id: int
    username: str
    full_name: str
    role: str
    is_active: bool
    created_at: str

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: str

class TokenData(BaseModel):
    username: Optional[str] = None
