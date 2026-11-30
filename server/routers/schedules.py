from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional
import aiosqlite
from auth import require_role

from database import get_db, now_local
from access_logic import load_access_context, normalize_key
from models import (
    ScheduleCreate,
    ScheduleUpdate,
    ScheduleResponse,
    ScheduleDoorBrief,
    ScheduleDuplicateRequest,
)

router = APIRouter(prefix="/api/schedules", tags=["Schedules"])

VALID_DAYS = {"mon", "tue", "wed", "thu", "fri", "sat", "sun"}
DAY_ORDER = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _validate_days(days_str: str) -> str:
    input_days = {d.strip().lower() for d in days_str.split(",") if d.strip()}
    invalid_days = input_days - VALID_DAYS
    if invalid_days or not input_days:
        raise HTTPException(
            status_code=400,
            detail=f"Hari tidak valid: {invalid_days}. Gunakan: {VALID_DAYS}"
        )
    return ",".join(sorted(input_days, key=lambda d: DAY_ORDER.index(d)))


def _validate_time(time_str: str, label: str = "waktu"):
    try:
        parts = time_str.split(":")
        h, m = int(parts[0]), int(parts[1])
        if not (0 <= h <= 23 and 0 <= m <= 59):
            raise ValueError
    except (ValueError, IndexError):
        raise HTTPException(status_code=400, detail=f"Format {label} tidak valid: {time_str}. Gunakan HH:MM")


async def _validate_door_binding(
    db: aiosqlite.Connection,
    door_scope: Optional[str],
    door_ids: Optional[list[int]]
) -> tuple[str, list[int]]:
    scope = (door_scope or "all").strip().lower()
    if scope not in ("all", "selected"):
        raise HTTPException(status_code=400, detail="door_scope harus 'all' atau 'selected'.")

    if scope == "all":
        return "all", []

    clean_ids = sorted({int(did) for did in (door_ids or [])})
    if not clean_ids:
        raise HTTPException(
            status_code=400,
            detail="Pilih minimal 1 pintu jika memilih mode Pintu Tertentu."
        )

    placeholders = ",".join("?" for _ in clean_ids)
    cur = await db.execute(f"SELECT id FROM doors WHERE id IN ({placeholders})", clean_ids)
    found_ids = {r["id"] for r in await cur.fetchall()}
    missing = [did for did in clean_ids if did not in found_ids]
    if missing:
        raise HTTPException(status_code=400, detail=f"ID pintu tidak ditemukan: {missing}")

    return "selected", clean_ids


async def _build_schedule_responses(
    db: aiosqlite.Connection,
    rows: list
) -> list[ScheduleResponse]:
    """Perkaya daftar jadwal dengan info pintu tertaut & ringkasan pemakaian secara batch."""
    if not rows:
        return []

    ctx = await load_access_context(db)

    # Hitung jumlah karyawan aktif per access_level (default) + divisi + manual
    cur = await db.execute(
        "SELECT id, division, access_level FROM cards WHERE is_active = 1"
    )
    active_cards = [dict(r) for r in await cur.fetchall()]

    # Peta cepat: level_key -> set card_id yang terpengaruh (minimal di 1 pintu atau default)
    affected_by_level: dict[str, set[int]] = {}
    for card in active_cards:
        base_key = normalize_key(card["access_level"])
        if base_key and base_key != "admin":
            affected_by_level.setdefault(base_key, set()).add(card["id"])

    for (did, div_key), dr in ctx.division_rules.items():
        if dr["allowed"] and dr.get("access_level"):
            lvl_key = normalize_key(dr["access_level"])
            for card in active_cards:
                if normalize_key(card["division"]) == div_key and normalize_key(card["access_level"]) != "admin":
                    affected_by_level.setdefault(lvl_key, set()).add(card["id"])

    for (cid, did), ov in ctx.card_overrides.items():
        if ov["allowed"] and ov.get("access_level"):
            lvl_key = normalize_key(ov["access_level"])
            affected_by_level.setdefault(lvl_key, set()).add(cid)

    # Peta ringkasan pemakaian eksplisit per (level_key, door_id)
    explicit_div_usage: dict[tuple[str, int], int] = {}
    for (did, _), dr in ctx.division_rules.items():
        if dr["allowed"] and dr.get("access_level"):
            k = (normalize_key(dr["access_level"]), did)
            explicit_div_usage[k] = explicit_div_usage.get(k, 0) + 1

    explicit_card_usage: dict[tuple[str, int], int] = {}
    for (_, did), ov in ctx.card_overrides.items():
        if ov["allowed"] and ov.get("access_level"):
            k = (normalize_key(ov["access_level"]), did)
            explicit_card_usage[k] = explicit_card_usage.get(k, 0) + 1

    schedule_door_map: dict[int, list[int]] = {}
    for s in ctx.schedules:
        schedule_door_map[s["id"]] = sorted(s["door_ids"])

    results: list[ScheduleResponse] = []
    for row in rows:
        sid = row["id"]
        scope = (row["door_scope"] if "door_scope" in row.keys() else "all") or "all"
        scope = scope.strip().lower()
        dids = schedule_door_map.get(sid, []) if scope == "selected" else []
        doors_brief = [
            ScheduleDoorBrief(
                id=ctx.doors_by_id[did]["id"],
                name=ctx.doors_by_id[did]["name"],
                esp_id=ctx.doors_by_id[did].get("esp_id"),
            )
            for did in dids if did in ctx.doors_by_id
        ]

        lvl_key = normalize_key(row["access_level"])
        # Tentukan pintu relevan untuk menghitung pemakaian eksplisit
        relevant_door_ids = dids if scope == "selected" else [d["id"] for d in ctx.doors]
        usage_parts = []
        for did in relevant_door_ids:
            dc = explicit_div_usage.get((lvl_key, did), 0)
            cc = explicit_card_usage.get((lvl_key, did), 0)
            if dc or cc:
                dname = ctx.doors_by_id.get(did, {}).get("name", f"Pintu #{did}")
                detail_bits = []
                if dc:
                    detail_bits.append(f"{dc} divisi")
                if cc:
                    detail_bits.append(f"{cc} manual")
                usage_parts.append(f"{dname} ({', '.join(detail_bits)})")

        results.append(
            ScheduleResponse(
                id=sid,
                access_level=row["access_level"],
                days=row["days"],
                time_start=row["time_start"],
                time_end=row["time_end"],
                is_active=bool(row["is_active"]),
                door_scope=scope,
                door_ids=dids,
                doors=doors_brief,
                affected_cards_count=len(affected_by_level.get(lvl_key, set())),
                explicit_usage_summary="; ".join(usage_parts) if usage_parts else None,
                created_at=row["created_at"],
                updated_at=row["updated_at"],
            )
        )

    return results


# ============================================
#  GET — List semua jadwal (dengan filter pintu)
# ============================================

@router.get("", response_model=list[ScheduleResponse])
async def list_schedules(
    access_level: Optional[str] = Query(None),
    door_id: Optional[str] = Query(None, description="'all' untuk Global saja, atau ID pintu untuk jadwal yang berlaku di pintu tsb"),
    only_specific: bool = Query(False, description="Jika true & door_id angka, hanya tampilkan yang khusus ditautkan ke pintu tsb"),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Dapatkan daftar semua rule jadwal beserta tautan pintu ESP32."""
    query = "SELECT * FROM schedules WHERE 1=1"
    params = []

    if access_level:
        query += " AND LOWER(access_level) = LOWER(?)"
        params.append(access_level.strip())

    query += " ORDER BY access_level COLLATE NOCASE ASC, id ASC"

    cursor = await db.execute(query, params)
    rows = await cursor.fetchall()
    responses = await _build_schedule_responses(db, rows)

    if door_id is not None and door_id.strip() != "":
        d_val = door_id.strip().lower()
        if d_val in ("all", "global"):
            responses = [r for r in responses if r.door_scope == "all"]
        else:
            try:
                target_did = int(d_val)
            except ValueError:
                raise HTTPException(status_code=400, detail="Parameter door_id tidak valid.")
            if only_specific:
                responses = [r for r in responses if r.door_scope == "selected" and target_did in r.door_ids]
            else:
                responses = [
                    r for r in responses
                    if r.door_scope == "all" or (r.door_scope == "selected" and target_did in r.door_ids)
                ]

    return responses


# ============================================
#  GET — List level akses unik dari jadwal
# ============================================

@router.get("/levels", response_model=list[str])
async def list_schedule_levels(
    door_id: Optional[int] = Query(None, description="Opsional: saring hanya jadwal yang sah untuk pintu ini"),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Dapatkan daftar nama unik jadwal yang ada di tabel schedules (bisa disaring per pintu)."""
    ctx = await load_access_context(db)
    return ctx.get_valid_levels_for_door(door_id)


# ============================================
#  POST — Tambah rule jadwal baru
# ============================================

@router.post("", response_model=ScheduleResponse, status_code=201)
async def create_schedule(
    schedule: ScheduleCreate,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Tambah rule jadwal akses baru dan tautkan ke Semua Pintu atau Pintu Tertentu."""
    lvl = schedule.access_level.strip()
    if lvl.lower() == "admin":
        raise HTTPException(
            status_code=400,
            detail="Admin selalu punya akses 24/7 di semua pintu dan tidak perlu dijadwalkan."
        )
    if not lvl:
        raise HTTPException(status_code=400, detail="Nama jadwal tidak boleh kosong.")

    normalized_days = _validate_days(schedule.days)
    _validate_time(schedule.time_start, "jam mulai")
    _validate_time(schedule.time_end, "jam selesai")
    door_scope, clean_door_ids = await _validate_door_binding(db, schedule.door_scope, schedule.door_ids)

    ts = now_local()
    cursor = await db.execute(
        """INSERT INTO schedules (access_level, days, time_start, time_end, door_scope, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?)""",
        (lvl, normalized_days, schedule.time_start, schedule.time_end, door_scope, ts, ts)
    )
    new_id = cursor.lastrowid

    if door_scope == "selected":
        for did in clean_door_ids:
            await db.execute(
                "INSERT OR IGNORE INTO schedule_doors (schedule_id, door_id) VALUES (?, ?)",
                (new_id, did)
            )

    await db.commit()

    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (new_id,))
    row = await cursor.fetchone()
    return (await _build_schedule_responses(db, [row]))[0]


# ============================================
#  PUT — Edit rule jadwal & tautan pintu
# ============================================

@router.put("/{schedule_id}", response_model=ScheduleResponse)
async def update_schedule(
    schedule_id: int,
    schedule: ScheduleUpdate,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Update rule jadwal termasuk tautan pintu (Semua Pintu / Pilih Pintu Tertentu)."""
    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
    existing = await cursor.fetchone()
    if not existing:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan")

    old_access_level = existing["access_level"]
    old_scope = (existing["door_scope"] if "door_scope" in existing.keys() else "all") or "all"
    cur_sd = await db.execute("SELECT door_id FROM schedule_doors WHERE schedule_id = ?", (schedule_id,))
    old_door_ids = {r["door_id"] for r in await cur_sd.fetchall()}

    new_access_level = None
    updates = []
    params = []

    if schedule.access_level is not None:
        new_access_level = schedule.access_level.strip()
        if new_access_level.lower() == "admin":
            raise HTTPException(status_code=400, detail="Level Admin tidak dapat dijadwalkan.")
        if not new_access_level:
            raise HTTPException(status_code=400, detail="Nama jadwal tidak boleh kosong.")
        updates.append("access_level = ?")
        params.append(new_access_level)

    if schedule.days is not None:
        normalized_days = _validate_days(schedule.days)
        updates.append("days = ?")
        params.append(normalized_days)

    if schedule.time_start is not None:
        _validate_time(schedule.time_start, "jam mulai")
        updates.append("time_start = ?")
        params.append(schedule.time_start)

    if schedule.time_end is not None:
        _validate_time(schedule.time_end, "jam selesai")
        updates.append("time_end = ?")
        params.append(schedule.time_end)

    if schedule.is_active is not None:
        updates.append("is_active = ?")
        params.append(1 if schedule.is_active else 0)

    door_binding_changed = (schedule.door_scope is not None) or (schedule.door_ids is not None)
    new_scope = old_scope
    new_door_ids = list(old_door_ids)

    if door_binding_changed:
        target_scope = schedule.door_scope if schedule.door_scope is not None else old_scope
        target_ids = schedule.door_ids if schedule.door_ids is not None else list(old_door_ids)
        new_scope, new_door_ids = await _validate_door_binding(db, target_scope, target_ids)
        updates.append("door_scope = ?")
        params.append(new_scope)

    if not updates and not door_binding_changed:
        raise HTTPException(status_code=400, detail="Tidak ada field yang diupdate")

    # Cek jika ada pintu yang dilepas sementara jadwal ini dipakai eksplisit di division/card override pintu tsb
    if door_binding_changed and not schedule.force_unlink:
        ctx = await load_access_context(db)
        all_door_ids = {d["id"] for d in ctx.doors}
        old_covered = all_door_ids if old_scope == "all" else old_door_ids
        new_covered = all_door_ids if new_scope == "all" else set(new_door_ids)
        removed_doors = old_covered - new_covered

        if removed_doors:
            # Cek apakah masih ada rule jadwal LAIN dengan nama sama yang mencakup pintu yang dilepas
            lvl_key = normalize_key(old_access_level)
            other_rules = [
                r for r in ctx.all_rules_by_level.get(lvl_key, [])
                if r["id"] != schedule_id and r["is_active"]
            ]
            conflicts = []
            for did in sorted(removed_doors):
                still_covered = any(
                    r["door_scope"] == "all" or (r["door_scope"] == "selected" and did in r["door_ids"])
                    for r in other_rules
                )
                if still_covered:
                    continue
                div_cnt = sum(
                    1 for (d_id, _), dr in ctx.division_rules.items()
                    if d_id == did and dr["allowed"] and normalize_key(dr.get("access_level")) == lvl_key
                )
                card_cnt = sum(
                    1 for (_, d_id), ov in ctx.card_overrides.items()
                    if d_id == did and ov["allowed"] and normalize_key(ov.get("access_level")) == lvl_key
                )
                if div_cnt or card_cnt:
                    dname = ctx.doors_by_id.get(did, {}).get("name", f"Pintu #{did}")
                    parts = []
                    if div_cnt:
                        parts.append(f"{div_cnt} divisi")
                    if card_cnt:
                        parts.append(f"{card_cnt} manual")
                    conflicts.append(f"{dname} ({', '.join(parts)})")

            if conflicts:
                raise HTTPException(
                    status_code=409,
                    detail=f"Jadwal '{old_access_level}' masih terpasang khusus di: {', '.join(conflicts)}. Konfirmasi untuk tetap melepas tautan pintu."
                )

    ts = now_local()
    updates.append("updated_at = ?")
    params.append(ts)
    params.append(schedule_id)

    await db.execute(f"UPDATE schedules SET {', '.join(updates)} WHERE id = ?", params)

    if door_binding_changed:
        await db.execute("DELETE FROM schedule_doors WHERE schedule_id = ?", (schedule_id,))
        if new_scope == "selected":
            for did in new_door_ids:
                await db.execute(
                    "INSERT OR IGNORE INTO schedule_doors (schedule_id, door_id) VALUES (?, ?)",
                    (schedule_id, did)
                )

    # Cascade rename jika nama jadwal berubah (terisolasi per pintu jika ada jadwal bernama sama di pintu lain)
    if new_access_level and new_access_level != old_access_level:
        cur_others = await db.execute(
            "SELECT id, door_scope FROM schedules WHERE LOWER(access_level) = LOWER(?) AND id != ?",
            (old_access_level, schedule_id)
        )
        other_same_name = await cur_others.fetchall()

        if new_scope == "selected" and other_same_name:
            # Cek apakah rule lain milik pintu berbeda; jika ya, rename hanya lingkup pintu ini
            if new_door_ids:
                ph = ",".join("?" for _ in new_door_ids)
                await db.execute(
                    f"""UPDATE division_door_access SET access_level = ?, updated_at = ?
                        WHERE LOWER(access_level) = LOWER(?) AND door_id IN ({ph})""",
                    [new_access_level, ts, old_access_level, *new_door_ids]
                )
                await db.execute(
                    f"""UPDATE card_door_access SET access_level = ?, updated_at = ?
                        WHERE LOWER(access_level) = LOWER(?) AND door_id IN ({ph})""",
                    [new_access_level, ts, old_access_level, *new_door_ids]
                )
        else:
            await db.execute(
                "UPDATE schedules SET access_level = ?, updated_at = ? WHERE LOWER(access_level) = LOWER(?)",
                (new_access_level, ts, old_access_level)
            )
            await db.execute(
                "UPDATE cards SET access_level = ?, updated_at = ? WHERE LOWER(access_level) = LOWER(?)",
                (new_access_level, ts, old_access_level)
            )
            await db.execute(
                "UPDATE division_door_access SET access_level = ?, updated_at = ? WHERE LOWER(access_level) = LOWER(?)",
                (new_access_level, ts, old_access_level)
            )
            await db.execute(
                "UPDATE card_door_access SET access_level = ?, updated_at = ? WHERE LOWER(access_level) = LOWER(?)",
                (new_access_level, ts, old_access_level)
            )

    await db.commit()

    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
    row = await cursor.fetchone()
    return (await _build_schedule_responses(db, [row]))[0]


# ============================================
#  POST — Duplikat jadwal ke pintu lain
# ============================================

@router.post("/{schedule_id}/duplicate", response_model=ScheduleResponse, status_code=201)
async def duplicate_schedule(
    schedule_id: int,
    req: ScheduleDuplicateRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Duplikat rule jadwal yang sudah ada ke pilihan pintu lain."""
    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
    existing = await cursor.fetchone()
    if not existing:
        raise HTTPException(status_code=404, detail="Jadwal sumber tidak ditemukan")

    target_name = (req.access_level or existing["access_level"]).strip()
    if target_name.lower() == "admin":
        raise HTTPException(status_code=400, detail="Level Admin tidak dapat dijadwalkan.")
    if not target_name:
        raise HTTPException(status_code=400, detail="Nama jadwal tidak boleh kosong.")

    door_scope, clean_door_ids = await _validate_door_binding(db, req.door_scope, req.door_ids)

    ts = now_local()
    cur = await db.execute(
        """INSERT INTO schedules (access_level, days, time_start, time_end, is_active, door_scope, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
        (
            target_name,
            existing["days"],
            existing["time_start"],
            existing["time_end"],
            existing["is_active"],
            door_scope,
            ts,
            ts,
        )
    )
    new_id = cur.lastrowid

    if door_scope == "selected":
        for did in clean_door_ids:
            await db.execute(
                "INSERT OR IGNORE INTO schedule_doors (schedule_id, door_id) VALUES (?, ?)",
                (new_id, did)
            )

    await db.commit()

    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (new_id,))
    row = await cursor.fetchone()
    return (await _build_schedule_responses(db, [row]))[0]


# ============================================
#  DELETE — Hapus rule jadwal
# ============================================

@router.delete("/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus rule jadwal jika tidak menjadi satu-satunya rule aktif yang sedang dipakai aturan pintu."""
    cursor = await db.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,))
    existing = await cursor.fetchone()
    if not existing:
        raise HTTPException(status_code=404, detail="Jadwal tidak ditemukan")

    ctx = await load_access_context(db)
    lvl_key = normalize_key(existing["access_level"])
    scope = (existing["door_scope"] if "door_scope" in existing.keys() else "all") or "all"
    cur_sd = await db.execute("SELECT door_id FROM schedule_doors WHERE schedule_id = ?", (schedule_id,))
    my_door_ids = {r["door_id"] for r in await cur_sd.fetchall()}

    covered_doors = {d["id"] for d in ctx.doors} if scope == "all" else my_door_ids
    other_rules = [r for r in ctx.all_rules_by_level.get(lvl_key, []) if r["id"] != schedule_id]

    blocking_usage = []
    for did in sorted(covered_doors):
        still_has_rule = any(
            r["door_scope"] == "all" or (r["door_scope"] == "selected" and did in r["door_ids"])
            for r in other_rules
        )
        if still_has_rule:
            continue
        div_cnt = sum(
            1 for (d_id, _), dr in ctx.division_rules.items()
            if d_id == did and dr["allowed"] and normalize_key(dr.get("access_level")) == lvl_key
        )
        card_cnt = sum(
            1 for (_, d_id), ov in ctx.card_overrides.items()
            if d_id == did and ov["allowed"] and normalize_key(ov.get("access_level")) == lvl_key
        )
        if div_cnt or card_cnt:
            dname = ctx.doors_by_id.get(did, {}).get("name", f"Pintu #{did}")
            bits = []
            if div_cnt:
                bits.append(f"{div_cnt} divisi")
            if card_cnt:
                bits.append(f"{card_cnt} manual")
            blocking_usage.append(f"{dname} ({', '.join(bits)})")

    if blocking_usage:
        raise HTTPException(
            status_code=400,
            detail=f"Tidak bisa menghapus jadwal '{existing['access_level']}' karena masih dipakai aktif oleh: {', '.join(blocking_usage)}."
        )

    await db.execute("DELETE FROM schedule_doors WHERE schedule_id = ?", (schedule_id,))
    await db.execute("DELETE FROM schedules WHERE id = ?", (schedule_id,))
    await db.commit()

    return {"message": "Jadwal berhasil dihapus", "id": schedule_id}
