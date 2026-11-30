from datetime import datetime
from typing import Optional
import aiosqlite

from database import WIB


# ============================================
#  Utilitas Dasar
# ============================================

def is_admin_level(level: Optional[str]) -> bool:
    """Cek apakah level adalah admin (case-insensitive)."""
    return (level or "").strip().lower() == "admin"


def normalize_key(value: Optional[str]) -> str:
    """Normalisasi teks untuk pencocokan case-insensitive."""
    return (value or "").strip().lower()


def is_within_schedule_rules(rules: list[dict], now_dt: Optional[datetime] = None) -> bool:
    """
    Cek apakah waktu sekarang berada dalam salah satu rule jadwal yang diberikan.
    Catatan: Caller wajib sudah membedakan kasus 'no_door_access' (has_any_active=True & rules=[])
    sebelum memanggil fungsi ini.
    """
    if not rules:
        return True

    now = now_dt or datetime.now(WIB)
    day_map = {0: "mon", 1: "tue", 2: "wed", 3: "thu", 4: "fri", 5: "sat", 6: "sun"}
    current_day = day_map[now.weekday()]
    current_time = now.strftime("%H:%M")

    for rule in rules:
        days = [d.strip().lower() for d in (rule.get("days") or "").split(",") if d.strip()]
        if current_day not in days:
            continue
        t_start = rule.get("time_start") or "00:00"
        t_end = rule.get("time_end") or "23:59"
        if t_start <= t_end:
            if t_start <= current_time <= t_end:
                return True
        else:
            # Rentang melewati tengah malam (contoh: 18:00 - 06:00)
            if current_time >= t_start or current_time <= t_end:
                return True

    return False


# ============================================
#  Resolver Pintu
# ============================================

async def resolve_door(
    db: aiosqlite.Connection,
    esp_id: Optional[str] = None,
    door_id: Optional[int] = None,
    door_name: Optional[str] = None
) -> Optional[dict]:
    """Cari baris pintu dari tabel doors berdasarkan door_id, esp_id, atau door_name."""
    row = None
    if door_id is not None:
        cur = await db.execute("SELECT * FROM doors WHERE id = ?", (door_id,))
        row = await cur.fetchone()
    if not row and esp_id:
        cur = await db.execute("SELECT * FROM doors WHERE esp_id = ?", (esp_id,))
        row = await cur.fetchone()
        if not row:
            cur = await db.execute(
                "SELECT * FROM doors WHERE LOWER(TRIM(esp_id)) = LOWER(TRIM(?))",
                (esp_id,)
            )
            row = await cur.fetchone()
    if not row and door_name:
        cur = await db.execute(
            "SELECT * FROM doors WHERE LOWER(TRIM(name)) = LOWER(TRIM(?))",
            (door_name,)
        )
        row = await cur.fetchone()
    return dict(row) if row else None


# ============================================
#  Konteks Evaluasi Akses Multi-Pintu (Batch / O(1) Query)
# ============================================

class AccessContext:
    """
    Menampung snapshot doors, schedules, schedule_doors, division_door_access,
    dan card_door_access dalam memori agar evaluasi ratusan kartu x banyak pintu
    berjalan tanpa N+1 query.
    """

    def __init__(
        self,
        doors: list[dict],
        schedules: list[dict],
        schedule_door_map: dict[int, set[int]],
        division_rules: dict[tuple[int, str], dict],
        card_overrides: dict[tuple[int, int], dict],
    ):
        self.doors: list[dict] = doors
        self.doors_by_id: dict[int, dict] = {d["id"]: d for d in doors}
        self.schedules: list[dict] = []
        self.active_rules_by_level: dict[str, list[dict]] = {}
        self.all_rules_by_level: dict[str, list[dict]] = {}
        self.division_rules = division_rules
        self.card_overrides = card_overrides

        for row in schedules:
            s = dict(row)
            s["door_scope"] = (s.get("door_scope") or "all").strip().lower()
            if s["door_scope"] not in ("all", "selected"):
                s["door_scope"] = "all"
            s["door_ids"] = set(schedule_door_map.get(s["id"], set()))
            s["is_active"] = bool(s.get("is_active", 1))
            self.schedules.append(s)

            key = normalize_key(s.get("access_level"))
            if not key:
                continue
            self.all_rules_by_level.setdefault(key, []).append(s)
            if s["is_active"]:
                self.active_rules_by_level.setdefault(key, []).append(s)

    def get_door_schedule_rules(
        self,
        access_level: Optional[str],
        door_id: Optional[int]
    ) -> tuple[bool, list[dict]]:
        """
        Ambil rule jadwal aktif untuk access_level tertentu di door_id tertentu.
        Return: (has_any_active_rule, matching_rules_for_door)
        - Prioritas: rule 'selected' yang mencakup door_id > rule 'all' (Semua Pintu).
        - Jika has_any_active_rule=True tetapi matching_rules_for_door=[], artinya
          jadwal tersebut memang HANYA ditautkan ke pintu lain -> no_door_access.
        """
        lvl_key = normalize_key(access_level)
        if not lvl_key:
            return False, []

        all_active = self.active_rules_by_level.get(lvl_key, [])
        if not all_active:
            return False, []

        if door_id is None:
            # Fallback untuk ESP32 yang belum terdaftar di tabel doors
            global_rules = [r for r in all_active if r["door_scope"] == "all"]
            return True, global_rules

        door_specific = [
            r for r in all_active
            if r["door_scope"] == "selected" and door_id in r["door_ids"]
        ]
        if door_specific:
            return True, door_specific

        global_rules = [r for r in all_active if r["door_scope"] == "all"]
        if global_rules:
            return True, global_rules

        return True, []

    def evaluate_card_at_door(self, card: dict, door: dict) -> dict:
        """
        Hitung akses efektif 1 kartu pada 1 pintu sesuai urutan prioritas Revisi 5:
        1. Admin -> wajib GRANT 24/7 semua pintu
        2. Override Manual perorangan (card_door_access)
        3. Aturan Divisi per pintu (division_door_access)
        4. Mode Pintu ('restricted' -> tolak; 'default' -> bawaan cards.access_level)
        5. Cek apakah jadwal terpilih tertaut ke pintu ini (schedule_doors / door_scope)
        """
        card_id = card["id"]
        card_level = (card.get("access_level") or "").strip()
        div_key = normalize_key(card.get("division"))
        door_id = door["id"]
        door_name = door["name"]
        esp_id = door.get("esp_id")
        door_mode = (door.get("access_mode") or "default").strip().lower()

        # 1. Admin — wajib semua pintu 24/7
        if is_admin_level(card_level):
            return {
                "door_id": door_id,
                "door_name": door_name,
                "esp_id": esp_id,
                "allowed": True,
                "access_level": "admin",
                "source": "admin",
                "reason": None,
                "blocked_by_schedule_door": False,
                "matching_rules": [],
                "has_any_active_rule": False,
                "unscheduled_warning": False,
                "is_admin_locked": True,
            }

        # 2. Manual perorangan
        ov = self.card_overrides.get((card_id, door_id))
        if ov is not None:
            if not ov["allowed"]:
                return {
                    "door_id": door_id,
                    "door_name": door_name,
                    "esp_id": esp_id,
                    "allowed": False,
                    "access_level": None,
                    "source": "manual",
                    "reason": "no_door_access",
                    "blocked_by_schedule_door": False,
                    "matching_rules": [],
                    "has_any_active_rule": False,
                    "unscheduled_warning": False,
                    "is_admin_locked": False,
                }
            chosen_level = (ov.get("access_level") or "").strip()
            source = "manual"
        # 3. Aturan Divisi
        elif div_key and (door_id, div_key) in self.division_rules:
            dr = self.division_rules[(door_id, div_key)]
            if not dr["allowed"]:
                return {
                    "door_id": door_id,
                    "door_name": door_name,
                    "esp_id": esp_id,
                    "allowed": False,
                    "access_level": None,
                    "source": "division",
                    "reason": "no_door_access",
                    "blocked_by_schedule_door": False,
                    "matching_rules": [],
                    "has_any_active_rule": False,
                    "unscheduled_warning": False,
                    "is_admin_locked": False,
                }
            chosen_level = (dr.get("access_level") or "").strip()
            source = "division"
        # 4. Mode pintu & bawaan kartu
        else:
            if door_mode == "restricted":
                return {
                    "door_id": door_id,
                    "door_name": door_name,
                    "esp_id": esp_id,
                    "allowed": False,
                    "access_level": None,
                    "source": "restricted",
                    "reason": "no_door_access",
                    "blocked_by_schedule_door": False,
                    "matching_rules": [],
                    "has_any_active_rule": False,
                    "unscheduled_warning": False,
                    "is_admin_locked": False,
                }
            chosen_level = card_level
            source = "default"

        # Pengaman jika data lama sempat menaruh "admin" di override/division
        if is_admin_level(chosen_level):
            return {
                "door_id": door_id,
                "door_name": door_name,
                "esp_id": esp_id,
                "allowed": True,
                "access_level": "admin",
                "source": source,
                "reason": None,
                "blocked_by_schedule_door": False,
                "matching_rules": [],
                "has_any_active_rule": False,
                "unscheduled_warning": False,
                "is_admin_locked": False,
            }

        # 5. Cek keterkaitan jadwal terhadap pintu ini
        has_any_active, matching_rules = self.get_door_schedule_rules(chosen_level, door_id)
        if has_any_active and not matching_rules:
            return {
                "door_id": door_id,
                "door_name": door_name,
                "esp_id": esp_id,
                "allowed": False,
                "access_level": chosen_level,
                "source": source,
                "reason": "no_door_access",
                "blocked_by_schedule_door": True,
                "matching_rules": [],
                "has_any_active_rule": True,
                "unscheduled_warning": False,
                "is_admin_locked": False,
            }

        unscheduled_warning = not has_any_active
        return {
            "door_id": door_id,
            "door_name": door_name,
            "esp_id": esp_id,
            "allowed": True,
            "access_level": chosen_level,
            "source": source,
            "reason": None,
            "blocked_by_schedule_door": False,
            "matching_rules": matching_rules,
            "has_any_active_rule": has_any_active,
            "unscheduled_warning": unscheduled_warning,
            "is_admin_locked": False,
        }

    def validate_level_for_door(self, access_level: Optional[str], door_id: int) -> tuple[bool, Optional[str]]:
        """
        Validasi apakah nama jadwal boleh dipasang ke door_id tertentu.
        - Menolak 'admin' (admin hanya lewat level kartu utama, bukan jadwal per pintu).
        - Jika jadwal sudah terdaftar di tabel schedules tetapi tidak tertaut ke door_id ini
          (hanya tertaut ke pintu lain), tolak dengan pesan jelas.
        """
        lvl = (access_level or "").strip()
        if not lvl:
            return False, "Nama jadwal tidak boleh kosong."
        if is_admin_level(lvl):
            return False, "Level 'admin' tidak bisa dipasang sebagai jadwal per pintu. Buat grup jadwal '24 Jam' untuk non-admin."

        lvl_key = normalize_key(lvl)
        all_rows = self.all_rules_by_level.get(lvl_key, [])
        if not all_rows:
            # Level belum punya rule di tabel schedules (legacy/custom) -> diizinkan
            return True, None

        # Cek apakah ada rule aktif yang mencakup door_id ini
        has_any_active, matching_active = self.get_door_schedule_rules(lvl, door_id)
        if has_any_active:
            if matching_active:
                return True, None
            linked_door_names = self._describe_linked_doors(self.active_rules_by_level.get(lvl_key, []))
            door_name = self.doors_by_id.get(door_id, {}).get("name", f"Pintu #{door_id}")
            return (
                False,
                f"Jadwal '{lvl}' tidak tertaut ke {door_name} (hanya berlaku untuk: {linked_door_names})."
            )

        # Semua rule untuk level ini sedang nonaktif; tetap cek apakah ada rule yang mencakup door_id ini
        covers_door = any(
            r["door_scope"] == "all" or (r["door_scope"] == "selected" and door_id in r["door_ids"])
            for r in all_rows
        )
        if not covers_door:
            linked_door_names = self._describe_linked_doors(all_rows)
            door_name = self.doors_by_id.get(door_id, {}).get("name", f"Pintu #{door_id}")
            return (
                False,
                f"Jadwal '{lvl}' tidak tertaut ke {door_name} (hanya berlaku untuk: {linked_door_names})."
            )

        return True, None

    def get_valid_levels_for_door(self, door_id: Optional[int] = None) -> list[str]:
        """
        Dapatkan daftar nama jadwal unik yang sah untuk door_id tertentu
        (tertaut ke door_id tersebut atau door_scope='all').
        Jika door_id=None, kembalikan semua nama jadwal unik di tabel schedules.
        """
        seen: dict[str, str] = {}
        for s in self.schedules:
            lvl = (s.get("access_level") or "").strip()
            if not lvl:
                continue
            if door_id is not None:
                covers = (
                    s["door_scope"] == "all"
                    or (s["door_scope"] == "selected" and door_id in s["door_ids"])
                )
                if not covers:
                    continue
            key = normalize_key(lvl)
            if key not in seen:
                seen[key] = lvl
        return sorted(seen.values(), key=lambda x: x.lower())

    def _describe_linked_doors(self, rules: list[dict]) -> str:
        door_ids: set[int] = set()
        for r in rules:
            if r["door_scope"] == "all":
                return "Semua Pintu"
            door_ids.update(r["door_ids"])
        if not door_ids:
            return "belum ada pintu tertaut"
        names = [self.doors_by_id.get(did, {}).get("name", f"Pintu #{did}") for did in sorted(door_ids)]
        return ", ".join(names)


async def load_access_context(db: aiosqlite.Connection) -> AccessContext:
    """Muat seluruh tabel konfigurasi akses multi-pintu dalam 5 query ringan."""
    cur = await db.execute("SELECT * FROM doors ORDER BY id ASC")
    doors = [dict(r) for r in await cur.fetchall()]

    cur = await db.execute("SELECT * FROM schedules ORDER BY access_level ASC, id ASC")
    schedules = [dict(r) for r in await cur.fetchall()]

    cur = await db.execute("SELECT schedule_id, door_id FROM schedule_doors")
    schedule_door_map: dict[int, set[int]] = {}
    for r in await cur.fetchall():
        schedule_door_map.setdefault(r["schedule_id"], set()).add(r["door_id"])

    cur = await db.execute("SELECT * FROM division_door_access")
    division_rules: dict[tuple[int, str], dict] = {}
    for r in await cur.fetchall():
        d = dict(r)
        d["allowed"] = bool(d["allowed"])
        division_rules[(d["door_id"], normalize_key(d["division"]))] = d

    cur = await db.execute("SELECT * FROM card_door_access")
    card_overrides: dict[tuple[int, int], dict] = {}
    for r in await cur.fetchall():
        d = dict(r)
        d["allowed"] = bool(d["allowed"])
        card_overrides[(d["card_id"], d["door_id"])] = d

    return AccessContext(
        doors=doors,
        schedules=schedules,
        schedule_door_map=schedule_door_map,
        division_rules=division_rules,
        card_overrides=card_overrides,
    )
