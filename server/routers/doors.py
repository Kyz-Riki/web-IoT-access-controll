from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional
from datetime import datetime
import asyncio
import aiosqlite
from auth import require_role
from config import HEARTBEAT_TIMEOUT_SEC, DATABASE_PATH

from database import get_db, now_local, WIB
from access_logic import load_access_context, normalize_key
from models import DoorResponse, DoorUpdate, CopyDoorAccessRequest
from routers import esp

router = APIRouter(prefix="/api/doors", tags=["Doors"])

# Background auto-relock fallback tasks (jika ESP32 versi lama belum kirim /door-status atau mendadak offline)
_relock_tasks: dict[str, asyncio.Task] = {}
REMOTE_UNLOCK_FALLBACK_SEC = 7.5


def cancel_auto_relock(esp_id: str):
    """Batalkan timer fallback auto-relock jika ESP32 sudah melaporkan status locked secara real-time."""
    if not esp_id:
        return
    key = esp_id.strip().lower()
    task = _relock_tasks.pop(key, None)
    if task and not task.done():
        task.cancel()


def schedule_auto_relock(door_id: int, esp_id: str, delay_sec: float = REMOTE_UNLOCK_FALLBACK_SEC):
    """Jadwalkan fallback pengembalian status ke locked apabila ESP32 belum melaporkan locked."""
    key = (esp_id or f"door-{door_id}").strip().lower()
    old_task = _relock_tasks.pop(key, None)
    if old_task and not old_task.done():
        old_task.cancel()

    async def _relock_worker():
        try:
            await asyncio.sleep(delay_sec)
            async with aiosqlite.connect(DATABASE_PATH) as conn:
                conn.row_factory = aiosqlite.Row
                cur = await conn.execute("SELECT id, esp_id, current_state FROM doors WHERE id = ?", (door_id,))
                row = await cur.fetchone()
                if row and row["current_state"] != "locked":
                    await conn.execute(
                        "UPDATE doors SET current_state = 'locked' WHERE id = ?",
                        (door_id,)
                    )
                    await conn.commit()
                    if esp.ws_manager:
                        await esp.ws_manager.broadcast({
                            "type": "door_status",
                            "esp_id": row["esp_id"] or esp_id,
                            "state": "locked"
                        })
        except asyncio.CancelledError:
            pass
        except Exception as e:
            print(f"[Doors] ⚠️ Auto-relock fallback error: {e}")
        finally:
            if _relock_tasks.get(key) is asyncio.current_task():
                _relock_tasks.pop(key, None)

    _relock_tasks[key] = asyncio.create_task(_relock_worker())


def _is_door_online(last_heartbeat: Optional[str]) -> bool:
    if not last_heartbeat:
        return False
    try:
        last_hb = datetime.fromisoformat(last_heartbeat)
        now_wib = datetime.now(WIB).replace(tzinfo=None)
        return (now_wib - last_hb).total_seconds() < HEARTBEAT_TIMEOUT_SEC
    except (ValueError, TypeError):
        return False


async def _build_door_response(
    db: aiosqlite.Connection,
    row,
    ctx=None,
    active_cards: Optional[list[dict]] = None
) -> DoorResponse:
    is_online = _is_door_online(row["last_heartbeat"])
    effective_state = row["current_state"]
    if not is_online:
        effective_state = "locked"
        if row["is_online"] or row["current_state"] != "locked":
            await db.execute(
                "UPDATE doors SET is_online = 0, current_state = 'locked' WHERE id = ?",
                (row["id"],)
            )
            await db.commit()

    if ctx is None:
        ctx = await load_access_context(db)
    if active_cards is None:
        cur = await db.execute("SELECT * FROM cards WHERE is_active = 1")
        active_cards = [dict(r) for r in await cur.fetchall()]

    door_dict = dict(row)
    did = door_dict["id"]
    access_mode = (door_dict.get("access_mode") or "default").strip().lower()

    allowed_count = sum(1 for c in active_cards if ctx.evaluate_card_at_door(c, door_dict)["allowed"])
    div_rules_count = sum(1 for (d_id, _) in ctx.division_rules.keys() if d_id == did)
    manual_count = sum(1 for (_, d_id) in ctx.card_overrides.keys() if d_id == did)

    row_keys = row.keys()
    exit_reader_raw = row["exit_reader"] if "exit_reader" in row_keys else None
    exit_reader = bool(exit_reader_raw) if exit_reader_raw is not None else None
    reader_out_idle_s = row["reader_out_idle_s"] if "reader_out_idle_s" in row_keys else None

    return DoorResponse(
        id=row["id"],
        name=row["name"],
        esp_id=row["esp_id"],
        mac_address=row["mac_address"] if "mac_address" in row_keys else None,
        ip_address=row["ip_address"] if "ip_address" in row_keys else None,
        current_state=effective_state,
        access_mode=access_mode,
        is_online=is_online,
        wifi_rssi=row["wifi_rssi"],
        uptime=row["uptime"],
        free_heap=row["free_heap"] if "free_heap" in row_keys else None,
        max_alloc_heap=row["max_alloc_heap"] if "max_alloc_heap" in row_keys else None,
        exit_reader=exit_reader,
        reader_out_idle_s=reader_out_idle_s,
        last_heartbeat=row["last_heartbeat"],
        last_activity=row["last_activity"],
        allowed_cards_count=allowed_count,
        division_rules_count=div_rules_count,
        manual_overrides_count=manual_count,
    )


# ============================================
#  GET — List semua pintu
# ============================================

@router.get("", response_model=list[DoorResponse])
async def list_doors(
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin', 'viewer']))
):
    """Dapatkan status semua pintu beserta statistik akses."""
    cursor = await db.execute("SELECT * FROM doors ORDER BY id ASC")
    rows = await cursor.fetchall()
    if not rows:
        return []

    ctx = await load_access_context(db)
    cur_cards = await db.execute("SELECT * FROM cards WHERE is_active = 1")
    active_cards = [dict(r) for r in await cur_cards.fetchall()]

    return [await _build_door_response(db, row, ctx, active_cards) for row in rows]


# ============================================
#  GET — Daftar karyawan & status efektif di 1 pintu
# ============================================

@router.get("/{door_id}/access")
async def list_door_access(
    door_id: int,
    search: Optional[str] = Query(None),
    division: Optional[str] = Query(None),
    status: Optional[str] = Query(None, description="'allowed' | 'denied' | 'manual' | 'admin'"),
    limit: int = Query(100, ge=1, le=500),
    offset: int = Query(0, ge=0),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Daftar karyawan beserta status akses efektif dan sumber aturan di pintu tertentu."""
    ctx = await load_access_context(db)
    door = ctx.doors_by_id.get(door_id)
    if not door:
        raise HTTPException(status_code=404, detail="Pintu tidak ditemukan")

    query = "SELECT * FROM cards WHERE 1=1"
    params = []

    if search:
        s_like = f"%{search.strip()}%"
        query += " AND (card_holder LIKE ? OR COALESCE(division, '') LIKE ? OR COALESCE(uid, '') LIKE ?)"
        params.extend([s_like, s_like, s_like])

    if division:
        if division == "__NONE__":
            query += " AND (division IS NULL OR TRIM(division) = '')"
        else:
            query += " AND LOWER(COALESCE(division, '')) = LOWER(?)"
            params.append(division.strip())

    query += " ORDER BY card_holder COLLATE NOCASE ASC"
    cur = await db.execute(query, params)
    cards = [dict(r) for r in await cur.fetchall()]

    items = []
    status_filter = (status or "").strip().lower()
    for c in cards:
        ev = ctx.evaluate_card_at_door(c, door)
        if status_filter == "allowed" and not ev["allowed"]:
            continue
        if status_filter == "denied" and ev["allowed"]:
            continue
        if status_filter == "manual" and ev["source"] != "manual":
            continue
        if status_filter == "admin" and ev["source"] != "admin":
            continue

        items.append({
            "card_id": c["id"],
            "uid": c.get("uid"),
            "employee_name": c["card_holder"],
            "division": c.get("division"),
            "default_access_level": c["access_level"],
            "is_active": bool(c["is_active"]),
            "allowed": ev["allowed"],
            "access_level": ev["access_level"],
            "source": ev["source"],
            "reason": ev["reason"],
            "blocked_by_schedule_door": ev["blocked_by_schedule_door"],
            "unscheduled_warning": ev["unscheduled_warning"],
            "is_admin_locked": ev["is_admin_locked"],
        })

    total = len(items)
    sliced = items[offset:offset + limit]
    return {
        "door": {
            "id": door["id"],
            "name": door["name"],
            "esp_id": door.get("esp_id"),
            "access_mode": (door.get("access_mode") or "default").strip().lower(),
            "valid_levels": ctx.get_valid_levels_for_door(door_id),
        },
        "total": total,
        "items": sliced,
    }


# ============================================
#  POST — Salin aturan divisi dari pintu lain
# ============================================

@router.post("/{door_id}/copy-from/{src_door_id}")
async def copy_door_access(
    door_id: int,
    src_door_id: int,
    req: CopyDoorAccessRequest = CopyDoorAccessRequest(),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Salin aturan divisi dari pintu sumber ke pintu tujuan."""
    if door_id == src_door_id:
        raise HTTPException(status_code=400, detail="Pintu sumber dan pintu tujuan tidak boleh sama.")

    ctx = await load_access_context(db)
    target_door = ctx.doors_by_id.get(door_id)
    src_door = ctx.doors_by_id.get(src_door_id)
    if not target_door:
        raise HTTPException(status_code=404, detail="Pintu tujuan tidak ditemukan.")
    if not src_door:
        raise HTTPException(status_code=404, detail="Pintu sumber tidak ditemukan.")

    ts = now_local()
    src_rules = [dr for (d_id, _), dr in ctx.division_rules.items() if d_id == src_door_id]

    copied = 0
    linked_schedules = 0
    skipped = []

    for dr in src_rules:
        div_name = dr["division"]
        allowed = bool(dr["allowed"])
        lvl = dr.get("access_level")

        if allowed and lvl:
            ok, _ = ctx.validate_level_for_door(lvl, door_id)
            if not ok:
                if req.copy_schedules:
                    # Tautkan jadwal spesifik sumber agar ikut mencakup pintu tujuan
                    lvl_key = normalize_key(lvl)
                    for s in ctx.all_rules_by_level.get(lvl_key, []):
                        if s["door_scope"] == "selected" and src_door_id in s["door_ids"]:
                            await db.execute(
                                "INSERT OR IGNORE INTO schedule_doors (schedule_id, door_id) VALUES (?, ?)",
                                (s["id"], door_id)
                            )
                            linked_schedules += 1
                else:
                    skipped.append(f"{div_name} ({lvl})")
                    continue

        cur = await db.execute(
            "SELECT id FROM division_door_access WHERE door_id = ? AND LOWER(division) = LOWER(?)",
            (door_id, div_name)
        )
        ex = await cur.fetchone()
        if ex:
            await db.execute(
                """UPDATE division_door_access SET division = ?, access_level = ?, allowed = ?, updated_at = ?
                   WHERE id = ?""",
                (div_name, lvl if allowed else None, 1 if allowed else 0, ts, ex["id"])
            )
        else:
            await db.execute(
                """INSERT INTO division_door_access (door_id, division, access_level, allowed, created_at, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?)""",
                (door_id, div_name, lvl if allowed else None, 1 if allowed else 0, ts, ts)
            )
        copied += 1

    await db.commit()
    return {
        "message": f"Berhasil menyalin {copied} aturan divisi dari '{src_door['name']}' ke '{target_door['name']}'.",
        "copied": copied,
        "linked_schedules": linked_schedules,
        "skipped": skipped,
    }


# ============================================
#  POST — Reset pintu ke default
# ============================================

@router.post("/{door_id}/reset")
async def reset_door_access(
    door_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus seluruh aturan divisi & override manual pintu ini dan kembalikan mode ke 'default'."""
    cur = await db.execute("SELECT id, name FROM doors WHERE id = ?", (door_id,))
    door = await cur.fetchone()
    if not door:
        raise HTTPException(status_code=404, detail="Pintu tidak ditemukan.")

    c1 = await db.execute("DELETE FROM division_door_access WHERE door_id = ?", (door_id,))
    c2 = await db.execute("DELETE FROM card_door_access WHERE door_id = ?", (door_id,))
    await db.execute("UPDATE doors SET access_mode = 'default' WHERE id = ?", (door_id,))
    await db.commit()

    return {
        "message": f"Pintu '{door['name']}' berhasil di-reset ke mode default.",
        "deleted_division_rules": c1.rowcount,
        "deleted_manual_overrides": c2.rowcount,
    }


# ============================================
#  POST — Remote unlock
# ============================================

@router.post("/{door_id}/unlock")
async def remote_unlock(
    door_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Remote unlock pintu dari web dashboard (emergency)."""
    cursor = await db.execute("SELECT * FROM doors WHERE id = ?", (door_id,))
    door = await cursor.fetchone()
    if not door:
        raise HTTPException(status_code=404, detail="Pintu tidak ditemukan")

    if not _is_door_online(door["last_heartbeat"]):
        await db.execute("UPDATE doors SET is_online = 0, current_state = 'locked' WHERE id = ?", (door_id,))
        await db.commit()
        raise HTTPException(status_code=503, detail="ESP32 sedang offline, tidak bisa remote unlock")

    esp_id = door["esp_id"]
    if esp_id:
        esp.set_pending_command(esp_id, "unlock")

    ts = now_local()
    await db.execute(
        "UPDATE doors SET current_state = 'unlocked', last_activity = ? WHERE id = ?",
        (ts, door_id)
    )

    admin_name = current_user.get("full_name") or current_user.get("username") or "Web Admin"
    remote_holder = f"{admin_name} (Remote Web)"
    cur_log = await db.execute(
        """INSERT INTO access_logs
           (uid, card_holder, division, access_level, status, denied_reason,
            door_name, door_id, direction, timestamp, received_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        ("REMOTE", remote_holder, "Remote Web", "admin", "granted", "remote_unlock", door["name"], door_id, None, ts, ts)
    )
    log_id = cur_log.lastrowid
    await db.commit()

    if esp.ws_manager:
        await esp.ws_manager.broadcast({
            "type": "door_status",
            "esp_id": esp_id,
            "state": "unlocked"
        })
        await esp.ws_manager.broadcast({
            "type": "tap",
            "id": log_id,
            "event_id": None,
            "uid": "REMOTE",
            "card_holder": remote_holder,
            "employee_name": remote_holder,
            "division": "Remote Web",
            "status": "granted",
            "reason": "remote_unlock",
            "door_name": door["name"],
            "door_id": door_id,
            "direction": None,
            "timestamp": ts,
            "received_at": ts,
            "late": False,
        })

    schedule_auto_relock(door_id, esp_id or "", REMOTE_UNLOCK_FALLBACK_SEC)

    return {"message": f"Perintah unlock berhasil dikirim ke {door['name']}", "door_id": door_id}


# ============================================
#  PUT — Update nama & mode akses pintu
# ============================================

@router.put("/{door_id}", response_model=DoorResponse)
async def update_door(
    door_id: int,
    door_update: DoorUpdate,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Ubah nama pintu dan/atau mode akses pintu ('default' / 'restricted')."""
    cursor = await db.execute("SELECT * FROM doors WHERE id = ?", (door_id,))
    target = await cursor.fetchone()
    if not target:
        raise HTTPException(status_code=404, detail="Pintu tidak ditemukan")

    updates = []
    params = []

    if door_update.name is not None:
        name = door_update.name.strip()
        if not name:
            raise HTTPException(status_code=400, detail="Nama pintu tidak boleh kosong")
        name_check = await db.execute("SELECT id FROM doors WHERE name = ? AND id != ?", (name, door_id))
        if await name_check.fetchone():
            raise HTTPException(status_code=400, detail=f"Pintu dengan nama '{name}' sudah digunakan")
        updates.append("name = ?")
        params.append(name)

    if door_update.access_mode is not None:
        mode = door_update.access_mode.strip().lower()
        if mode not in ("default", "restricted"):
            raise HTTPException(status_code=400, detail="Mode akses harus 'default' atau 'restricted'.")
        updates.append("access_mode = ?")
        params.append(mode)

    if not updates:
        raise HTTPException(status_code=400, detail="Tidak ada perubahan yang dikirim.")

    params.append(door_id)
    await db.execute(f"UPDATE doors SET {', '.join(updates)} WHERE id = ?", params)
    await db.commit()

    cursor = await db.execute("SELECT * FROM doors WHERE id = ?", (door_id,))
    row = await cursor.fetchone()
    return await _build_door_response(db, row)


# ============================================
#  DELETE — Hapus pintu / perangkat ESP
# ============================================

@router.delete("/{door_id}")
async def delete_door(
    door_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus data pintu / perangkat ESP beserta seluruh aturan terkait secara bersih."""
    cursor = await db.execute("SELECT id, name, esp_id FROM doors WHERE id = ?", (door_id,))
    target = await cursor.fetchone()
    if not target:
        raise HTTPException(status_code=404, detail="Pintu tidak ditemukan")

    await db.execute("DELETE FROM schedule_doors WHERE door_id = ?", (door_id,))
    await db.execute("DELETE FROM division_door_access WHERE door_id = ?", (door_id,))
    await db.execute("DELETE FROM card_door_access WHERE door_id = ?", (door_id,))
    await db.execute("DELETE FROM doors WHERE id = ?", (door_id,))
    await db.commit()

    return {"message": f"Pintu '{target['name']}' ({target['esp_id']}) berhasil dihapus", "id": door_id}
