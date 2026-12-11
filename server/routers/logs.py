from fastapi import APIRouter, Depends, HTTPException, Query
from typing import Optional
from datetime import datetime, timedelta
import aiosqlite
from auth import require_role

from database import get_db, WIB
from models import AccessLogResponse, LogBulkDeleteRequest, LogPurgeRequest

router = APIRouter(prefix="/api/logs", tags=["Logs"])


async def _apply_log_filters(
    db: aiosqlite.Connection,
    query: str,
    params: list,
    search: Optional[str],
    status: Optional[str],
    date_from: Optional[str],
    date_to: Optional[str],
    door_id: Optional[int],
    door_name: Optional[str],
    direction: Optional[str] = None,
):
    if search:
        s = f"%{search}%"
        query += " AND (card_holder LIKE ? OR uid LIKE ? OR COALESCE(division, '') LIKE ?)"
        params.extend([s, s, s])

    if status:
        query += " AND status = ?"
        params.append(status)

    if direction:
        dir_clean = direction.strip().lower()
        if dir_clean in ("in", "out"):
            query += " AND direction = ?"
            params.append(dir_clean)
        elif dir_clean in ("none", "null"):
            query += " AND direction IS NULL"
        else:
            raise HTTPException(
                status_code=400,
                detail="Filter arah (direction) harus 'in', 'out', atau 'none'."
            )

    if date_from:
        query += " AND DATE(timestamp) >= ?"
        params.append(date_from)

    if date_to:
        query += " AND DATE(timestamp) <= ?"
        params.append(date_to)

    if door_id is not None:
        # Cocokkan door_id langsung, atau nama pintu untuk log lama yang belum memiliki door_id
        cur = await db.execute("SELECT name FROM doors WHERE id = ?", (door_id,))
        drow = await cur.fetchone()
        if drow:
            query += " AND (door_id = ? OR (door_id IS NULL AND LOWER(COALESCE(door_name, '')) = LOWER(?)))"
            params.extend([door_id, drow["name"]])
        else:
            query += " AND door_id = ?"
            params.append(door_id)
    elif door_name:
        query += " AND LOWER(COALESCE(door_name, '')) = LOWER(?)"
        params.append(door_name.strip())

    return query, params


# ============================================
#  GET — List log akses
# ============================================

@router.get("", response_model=list[AccessLogResponse])
async def list_logs(
    search: Optional[str] = Query(None, description="Cari berdasarkan nama, divisi, atau UID"),
    status: Optional[str] = Query(None, description="Filter: granted / denied"),
    direction: Optional[str] = Query(None, description="Filter arah: in / out / none"),
    date_from: Optional[str] = Query(None, description="Dari tanggal (YYYY-MM-DD)"),
    date_to: Optional[str] = Query(None, description="Sampai tanggal (YYYY-MM-DD)"),
    door_id: Optional[int] = Query(None, description="Filter berdasarkan ID pintu"),
    door_name: Optional[str] = Query(None, description="Filter berdasarkan nama pintu"),
    after_id: Optional[int] = Query(None, ge=0, description="Ambil log dengan id > after_id (urut id ASC, untuk sinkronisasi Odoo)"),
    page: int = Query(1, ge=1),
    per_page: int = Query(25, ge=1, le=100),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin', 'viewer']))
):
    """Dapatkan history log tap kartu."""
    query = "SELECT * FROM access_logs WHERE 1=1"
    params = []
    query, params = await _apply_log_filters(
        db, query, params, search, status, date_from, date_to, door_id, door_name, direction
    )

    if after_id is not None:
        query += " AND id > ? ORDER BY id ASC LIMIT ?"
        params.extend([after_id, per_page])
    else:
        query += " ORDER BY timestamp DESC, id DESC LIMIT ? OFFSET ?"
        params.extend([per_page, (page - 1) * per_page])

    cursor = await db.execute(query, params)
    rows = await cursor.fetchall()

    result = []
    for row in rows:
        row_keys = row.keys()
        is_btn = (row["uid"] or "").upper() == "BUTTON" or (row["denied_reason"] or "").lower() == "manual_unlock"
        holder = row["card_holder"] or ("Push Button (Tombol Keluar)" if is_btn else None)
        div = (row["division"] if "division" in row_keys else None) or ("Tombol Fisik" if is_btn else None)
        lvl = "Manual" if (is_btn and (row["access_level"] or "").lower() in ("", "physical")) else row["access_level"]
        result.append(
            AccessLogResponse(
                id=row["id"],
                uid=row["uid"],
                card_holder=holder,
                employee_name=holder,
                division=div,
                access_level=lvl,
                status=row["status"],
                denied_reason=row["denied_reason"],
                door_name=row["door_name"],
                door_id=row["door_id"] if "door_id" in row_keys else None,
                direction=row["direction"] if "direction" in row_keys else None,
                timestamp=row["timestamp"],
                received_at=row["received_at"] if "received_at" in row_keys else None,
            )
        )
    return result


# ============================================
#  GET — Total log (untuk pagination)
# ============================================

@router.get("/count")
async def count_logs(
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    direction: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    door_id: Optional[int] = Query(None),
    door_name: Optional[str] = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin', 'viewer']))
):
    """Dapatkan total jumlah log."""
    query = "SELECT COUNT(*) as total FROM access_logs WHERE 1=1"
    params = []
    query, params = await _apply_log_filters(
        db, query, params, search, status, date_from, date_to, door_id, door_name, direction
    )

    cursor = await db.execute(query, params)
    row = await cursor.fetchone()
    return {"total": row["total"]}


# ============================================
#  GET — Export CSV
# ============================================

@router.get("/export")
async def export_logs_csv(
    search: Optional[str] = Query(None),
    status: Optional[str] = Query(None),
    direction: Optional[str] = Query(None),
    date_from: Optional[str] = Query(None),
    date_to: Optional[str] = Query(None),
    door_id: Optional[int] = Query(None),
    door_name: Optional[str] = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin', 'viewer']))
):
    """Export log akses dalam format CSV (UTF-8 BOM untuk Excel)."""
    from fastapi.responses import StreamingResponse
    import csv
    import io

    query = "SELECT * FROM access_logs WHERE 1=1"
    params = []
    query, params = await _apply_log_filters(
        db, query, params, search, status, date_from, date_to, door_id, door_name, direction
    )
    query += " ORDER BY timestamp DESC, id DESC"

    cursor = await db.execute(query, params)
    rows = await cursor.fetchall()

    reason_labels = {
        "no_door_access": "Tidak punya akses pintu ini",
        "out_of_schedule": "Di luar jadwal",
        "blocked": "Kartu diblokir",
        "unregistered": "Kartu tidak terdaftar",
        "remote_unlock": "Remote Web",
        "manual_unlock": "Tombol Keluar",
    }
    direction_labels = {
        "in": "Masuk",
        "out": "Keluar",
    }

    output = io.StringIO()
    output.write("\ufeff")
    writer = csv.writer(output)
    writer.writerow(["Timestamp", "UID", "Nama Karyawan", "Divisi", "Jadwal / Level", "Status", "Keterangan", "Pintu", "Arah", "Diterima Server"])

    for row in rows:
        row_keys = row.keys()
        is_btn = (row["uid"] or "").upper() == "BUTTON" or (row["denied_reason"] or "").lower() == "manual_unlock"
        is_remote = (row["uid"] or "").upper() == "REMOTE" or (row["denied_reason"] or "").lower() == "remote_unlock"
        holder = row["card_holder"] or ("Push Button (Tombol Keluar)" if is_btn else "")
        division = (row["division"] if "division" in row_keys else None) or ("Tombol Fisik" if is_btn else "")
        lvl = "Manual" if (is_btn and (row["access_level"] or "").lower() in ("", "physical")) else (row["access_level"] or "")
        raw_reason = row["denied_reason"] or ""
        reason_text = reason_labels.get(raw_reason.lower(), raw_reason)
        raw_dir = (row["direction"] if "direction" in row_keys else None) or ""
        dir_text = direction_labels.get(raw_dir.strip().lower(), "Remote" if is_remote else "-")
        recv_at = (row["received_at"] if "received_at" in row_keys else None) or row["timestamp"]
        writer.writerow([
            row["timestamp"],
            row["uid"],
            holder,
            division,
            lvl,
            row["status"],
            reason_text,
            row["door_name"],
            dir_text,
            recv_at,
        ])

    output.seek(0)
    return StreamingResponse(
        iter([output.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": "attachment; filename=access_logs.csv"}
    )


# ============================================
#  Helper — Bangun Kondisi WHERE untuk Purge
# ============================================

async def _build_purge_where(
    db: aiosqlite.Connection,
    req: LogPurgeRequest
) -> tuple[str, list, Optional[str]]:
    """Bangun klausa WHERE dan parameter untuk preview/eksekusi bersihkan log."""
    mode = (req.mode or "").strip().lower()
    if mode not in ("filtered", "older_than_days", "all"):
        raise HTTPException(status_code=400, detail="Mode harus 'filtered', 'older_than_days', atau 'all'.")

    if mode == "filtered":
        has_any_filter = any([
            (req.search or "").strip(),
            (req.status or "").strip(),
            (req.direction or "").strip(),
            (req.date_from or "").strip(),
            (req.date_to or "").strip(),
            req.door_id is not None,
            (req.door_name or "").strip(),
        ])
        if not has_any_filter:
            raise HTTPException(
                status_code=400,
                detail="Pasang minimal 1 filter (pencarian, pintu, status, arah, atau tanggal) untuk mode Sesuai Filter. Gunakan mode Hapus Semua jika ingin menghapus seluruh log."
            )
        where_sql, params = await _apply_log_filters(
            db,
            "WHERE 1=1",
            [],
            (req.search or "").strip() or None,
            (req.status or "").strip() or None,
            (req.date_from or "").strip() or None,
            (req.date_to or "").strip() or None,
            req.door_id,
            (req.door_name or "").strip() or None,
            (req.direction or "").strip() or None,
        )
        return where_sql, params, None

    if mode == "older_than_days":
        days = req.older_than_days
        if days is None or days < 1 or days > 3650:
            raise HTTPException(status_code=400, detail="Jumlah hari harus antara 1 sampai 3650.")
        cutoff = (datetime.now(WIB) - timedelta(days=days)).strftime("%Y-%m-%d %H:%M:%S")
        return "WHERE timestamp < ?", [cutoff], cutoff

    # mode == "all"
    return "WHERE 1=1", [], None


# ============================================
#  POST — Hapus Log Terpilih (Checkbox)
# ============================================

@router.post("/delete-bulk")
async def delete_logs_bulk(
    req: LogBulkDeleteRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus beberapa baris log akses berdasarkan daftar ID (khusus owner & admin)."""
    unique_ids = sorted({int(i) for i in (req.ids or [])})
    if not unique_ids:
        raise HTTPException(status_code=400, detail="Pilih minimal 1 log untuk dihapus.")

    placeholders = ",".join("?" for _ in unique_ids)
    cur = await db.execute(f"DELETE FROM access_logs WHERE id IN ({placeholders})", unique_ids)
    deleted = cur.rowcount or 0
    await db.commit()

    print(f"[Logs] 🗑️ User '{current_user['username']}' ({current_user['role']}) menghapus {deleted} log terpilih")
    return {"message": f"{deleted} log akses berhasil dihapus.", "deleted": deleted}


# ============================================
#  POST — Preview Jumlah Log yang Akan Dibersihkan
# ============================================

@router.post("/purge/preview")
async def preview_purge_logs(
    req: LogPurgeRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hitung jumlah baris log yang akan terhapus sebelum eksekusi Bersihkan Log."""
    where_sql, params, cutoff = await _build_purge_where(db, req)
    cur = await db.execute(f"SELECT COUNT(*) as total FROM access_logs {where_sql}", params)
    row = await cur.fetchone()
    return {
        "mode": req.mode.strip().lower(),
        "count": row["total"] or 0,
        "cutoff": cutoff,
    }


# ============================================
#  POST — Eksekusi Bersihkan Log (Filter / Umur / Semua)
# ============================================

@router.post("/purge")
async def purge_logs(
    req: LogPurgeRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus massal log akses berdasarkan filter, umur hari, atau semua log (khusus owner & admin)."""
    mode = (req.mode or "").strip().lower()
    if mode == "all":
        if (req.confirm_text or "").strip().upper() != "HAPUS":
            raise HTTPException(
                status_code=400,
                detail="Ketik 'HAPUS' pada kolom konfirmasi untuk menghapus semua log akses."
            )

    where_sql, params, cutoff = await _build_purge_where(db, req)
    cur = await db.execute(f"DELETE FROM access_logs {where_sql}", params)
    deleted = cur.rowcount or 0
    await db.commit()

    print(f"[Logs] 🗑️ User '{current_user['username']}' ({current_user['role']}) membersihkan {deleted} log (mode={mode})")
    return {
        "message": f"{deleted} log akses berhasil dibersihkan.",
        "mode": mode,
        "deleted": deleted,
        "cutoff": cutoff,
    }


# ============================================
#  DELETE — Hapus 1 Baris Log Akses
# ============================================

@router.delete("/{log_id}")
async def delete_single_log(
    log_id: int,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hapus 1 baris log akses (khusus owner & admin)."""
    cur = await db.execute("SELECT id FROM access_logs WHERE id = ?", (log_id,))
    if not await cur.fetchone():
        raise HTTPException(status_code=404, detail="Log akses tidak ditemukan.")

    await db.execute("DELETE FROM access_logs WHERE id = ?", (log_id,))
    await db.commit()

    print(f"[Logs] 🗑️ User '{current_user['username']}' ({current_user['role']}) menghapus log #{log_id}")
    return {"message": "Log akses berhasil dihapus.", "id": log_id}
