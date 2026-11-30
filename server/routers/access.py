from fastapi import APIRouter, Depends, HTTPException
import aiosqlite
from auth import require_role

from database import get_db, now_local
from access_logic import (
    load_access_context,
    is_admin_level,
    normalize_key,
)
from models import BulkAccessRequest

router = APIRouter(prefix="/api/access", tags=["Multi-Door Access"])


async def _upsert_division_rule(
    db: aiosqlite.Connection,
    door_id: int,
    division: str,
    access_level: str | None,
    allowed: bool,
    ts: str
):
    """Simpan atau perbarui aturan divisi per pintu secara case-insensitive."""
    cur = await db.execute(
        "SELECT id FROM division_door_access WHERE door_id = ? AND LOWER(division) = LOWER(?)",
        (door_id, division)
    )
    row = await cur.fetchone()
    if row:
        await db.execute(
            """UPDATE division_door_access
               SET division = ?, access_level = ?, allowed = ?, updated_at = ?
               WHERE id = ?""",
            (division, access_level, 1 if allowed else 0, ts, row["id"])
        )
    else:
        await db.execute(
            """INSERT INTO division_door_access (door_id, division, access_level, allowed, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?)""",
            (door_id, division, access_level, 1 if allowed else 0, ts, ts)
        )


async def _upsert_card_override(
    db: aiosqlite.Connection,
    card_id: int,
    door_id: int,
    access_level: str | None,
    allowed: bool,
    ts: str
):
    """Simpan atau perbarui override manual per karyawan per pintu."""
    await db.execute(
        """INSERT INTO card_door_access (card_id, door_id, access_level, allowed, created_at, updated_at)
           VALUES (?, ?, ?, ?, ?, ?)
           ON CONFLICT(card_id, door_id) DO UPDATE SET
               access_level = excluded.access_level,
               allowed = excluded.allowed,
               updated_at = excluded.updated_at""",
        (card_id, door_id, access_level, 1 if allowed else 0, ts, ts)
    )


async def _prepare_bulk_plan(db: aiosqlite.Connection, req: BulkAccessRequest):
    """Validasi request edit massal dan hitung preview dampak per pintu."""
    target = (req.target or "").strip().lower()
    if target not in ("division", "cards"):
        raise HTTPException(status_code=400, detail="Target harus 'division' atau 'cards'.")

    ctx = await load_access_context(db)

    active_actions = []
    seen_doors = set()
    for act in req.doors:
        mode = (act.mode or "unchanged").strip().lower()
        if mode == "unchanged":
            continue
        if mode not in ("level", "deny", "reset"):
            raise HTTPException(status_code=400, detail=f"Mode pintu tidak valid: {act.mode}")
        if act.door_id not in ctx.doors_by_id:
            raise HTTPException(status_code=404, detail=f"Pintu ID {act.door_id} tidak ditemukan.")
        if act.door_id in seen_doors:
            continue
        seen_doors.add(act.door_id)

        clean_level = None
        if mode == "level":
            ok, err = ctx.validate_level_for_door(act.access_level, act.door_id)
            if not ok:
                raise HTTPException(status_code=400, detail=err)
            clean_level = (act.access_level or "").strip()

        active_actions.append({
            "door_id": act.door_id,
            "door": ctx.doors_by_id[act.door_id],
            "mode": mode,
            "access_level": clean_level,
        })

    if not active_actions:
        raise HTTPException(status_code=400, detail="Pilih minimal 1 pintu yang ingin diubah.")

    # Ambil kartu target
    clean_divisions: list[str] = []
    include_none_division = False

    if target == "division":
        if not req.divisions:
            raise HTTPException(status_code=400, detail="Pilih minimal 1 divisi.")
        for d in req.divisions:
            ds = (d or "").strip()
            if not ds:
                continue
            if ds == "__NONE__":
                include_none_division = True
            else:
                clean_divisions.append(ds)
        if not clean_divisions and not include_none_division:
            raise HTTPException(status_code=400, detail="Pilih minimal 1 divisi.")

        cur = await db.execute("SELECT * FROM cards ORDER BY id ASC")
        all_cards = [dict(r) for r in await cur.fetchall()]
        div_keys = {normalize_key(d) for d in clean_divisions}
        target_cards = []
        for c in all_cards:
            c_div = normalize_key(c.get("division"))
            if c_div and c_div in div_keys:
                target_cards.append(c)
            elif not c_div and include_none_division:
                target_cards.append(c)
    else:
        if not req.card_ids:
            raise HTTPException(status_code=400, detail="Pilih minimal 1 karyawan.")
        unique_ids = sorted({int(cid) for cid in req.card_ids})
        ph = ",".join("?" for _ in unique_ids)
        cur = await db.execute(f"SELECT * FROM cards WHERE id IN ({ph}) ORDER BY id ASC", unique_ids)
        target_cards = [dict(r) for r in await cur.fetchall()]
        if not target_cards:
            raise HTTPException(status_code=404, detail="Karyawan terpilih tidak ditemukan.")

    admin_cards = [c for c in target_cards if is_admin_level(c.get("access_level"))]
    non_admin_cards = [c for c in target_cards if not is_admin_level(c.get("access_level"))]

    # Hitung preview dampak per pintu
    per_door_preview = []
    total_manual_preserved = 0
    total_manual_overwritten = 0

    for act in active_actions:
        door = act["door"]
        door_id = act["door_id"]
        mode = act["mode"]
        new_level = act["access_level"]

        gained = 0
        lost = 0
        changed_schedule = 0
        unchanged = 0
        manual_preserved = 0
        manual_overwritten = 0

        for card in non_admin_cards:
            before = ctx.evaluate_card_at_door(card, door)
            has_manual = (card["id"], door_id) in ctx.card_overrides

            # Jika target divisi dan karyawan punya manual serta overwrite_manual=False -> dipertahankan
            if target == "division" and has_manual and not req.overwrite_manual:
                manual_preserved += 1
                unchanged += 1
                continue

            if target == "division" and has_manual and req.overwrite_manual:
                manual_overwritten += 1

            # Simulasikan state sesudah perubahan
            if mode == "deny":
                after_allowed = False
                after_level = None
            elif mode == "level":
                has_any, rules = ctx.get_door_schedule_rules(new_level, door_id)
                after_allowed = not (has_any and not rules)
                after_level = new_level
            else:
                # reset: kembali ke level di bawahnya
                if target == "cards":
                    div_key = normalize_key(card.get("division"))
                    if div_key and (door_id, div_key) in ctx.division_rules:
                        dr = ctx.division_rules[(door_id, div_key)]
                        if not dr["allowed"]:
                            after_allowed, after_level = False, None
                        else:
                            has_any, rules = ctx.get_door_schedule_rules(dr["access_level"], door_id)
                            after_allowed = not (has_any and not rules)
                            after_level = dr["access_level"]
                    elif (door.get("access_mode") or "default").lower() == "restricted":
                        after_allowed, after_level = False, None
                    else:
                        has_any, rules = ctx.get_door_schedule_rules(card["access_level"], door_id)
                        after_allowed = not (has_any and not rules)
                        after_level = card["access_level"]
                else:
                    if (door.get("access_mode") or "default").lower() == "restricted":
                        after_allowed, after_level = False, None
                    else:
                        has_any, rules = ctx.get_door_schedule_rules(card["access_level"], door_id)
                        after_allowed = not (has_any and not rules)
                        after_level = card["access_level"]

            if not before["allowed"] and after_allowed:
                gained += 1
            elif before["allowed"] and not after_allowed:
                lost += 1
            elif before["allowed"] and after_allowed and normalize_key(before["access_level"]) != normalize_key(after_level):
                changed_schedule += 1
            else:
                unchanged += 1

        total_manual_preserved += manual_preserved
        total_manual_overwritten += manual_overwritten

        per_door_preview.append({
            "door_id": door_id,
            "door_name": door["name"],
            "esp_id": door.get("esp_id"),
            "mode": mode,
            "access_level": new_level,
            "will_change": gained + lost + changed_schedule,
            "gained_access": gained,
            "lost_access": lost,
            "schedule_changed": changed_schedule,
            "unchanged": unchanged,
            "manual_preserved": manual_preserved,
            "manual_overwritten": manual_overwritten,
        })

    preview = {
        "target": target,
        "total_target_cards": len(target_cards),
        "affected_non_admin_cards": len(non_admin_cards),
        "skipped_admin": len(admin_cards),
        "overwrite_manual": req.overwrite_manual,
        "total_manual_preserved": total_manual_preserved,
        "total_manual_overwritten": total_manual_overwritten,
        "doors": per_door_preview,
    }

    return {
        "target": target,
        "clean_divisions": clean_divisions,
        "include_none_division": include_none_division,
        "active_actions": active_actions,
        "non_admin_cards": non_admin_cards,
        "admin_cards": admin_cards,
        "preview": preview,
    }


# ============================================
#  POST — Preview Dampak Edit Jadwal Massal
# ============================================

@router.post("/bulk/preview")
async def preview_bulk_access(
    req: BulkAccessRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Hitung preview dampak sebelum menyimpan Edit Jadwal Massal."""
    plan = await _prepare_bulk_plan(db, req)
    return plan["preview"]


# ============================================
#  POST — Terapkan Edit Jadwal Massal
# ============================================

@router.post("/bulk")
async def apply_bulk_access(
    req: BulkAccessRequest,
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """
    Terapkan jadwal per pintu secara massal (per divisi atau per karyawan terpilih).
    - Admin selalu dilewati (wajib 24/7 semua pintu).
    - Pada mode per divisi, jadwal manual perorangan dipertahankan kecuali overwrite_manual=True.
    """
    plan = await _prepare_bulk_plan(db, req)
    ts = now_local()

    target = plan["target"]
    active_actions = plan["active_actions"]
    non_admin_cards = plan["non_admin_cards"]

    if target == "division":
        # 1. Simpan aturan divisi untuk setiap divisi bernama
        for div_name in plan["clean_divisions"]:
            for act in active_actions:
                did = act["door_id"]
                mode = act["mode"]
                if mode == "reset":
                    await db.execute(
                        "DELETE FROM division_door_access WHERE door_id = ? AND LOWER(division) = LOWER(?)",
                        (did, div_name)
                    )
                elif mode == "deny":
                    await _upsert_division_rule(db, did, div_name, None, False, ts)
                elif mode == "level":
                    await _upsert_division_rule(db, did, div_name, act["access_level"], True, ts)

                if req.overwrite_manual:
                    # Hapus override manual pada karyawan non-admin di divisi & pintu ini
                    div_card_ids = [
                        c["id"] for c in non_admin_cards
                        if normalize_key(c.get("division")) == normalize_key(div_name)
                    ]
                    if div_card_ids:
                        ph = ",".join("?" for _ in div_card_ids)
                        await db.execute(
                            f"DELETE FROM card_door_access WHERE door_id = ? AND card_id IN ({ph})",
                            [did, *div_card_ids]
                        )

        # 2. Jika user memilih '__NONE__' (Tanpa Divisi), terapkan ke karyawan tanpa divisi sebagai override
        if plan["include_none_division"]:
            no_div_cards = [c for c in non_admin_cards if not normalize_key(c.get("division"))]
            for card in no_div_cards:
                for act in active_actions:
                    did = act["door_id"]
                    mode = act["mode"]
                    if mode == "reset":
                        await db.execute(
                            "DELETE FROM card_door_access WHERE card_id = ? AND door_id = ?",
                            (card["id"], did)
                        )
                    elif mode == "deny":
                        await _upsert_card_override(db, card["id"], did, None, False, ts)
                    elif mode == "level":
                        await _upsert_card_override(db, card["id"], did, act["access_level"], True, ts)
    else:
        # Target = karyawan terpilih -> simpan sebagai override manual
        for card in non_admin_cards:
            for act in active_actions:
                did = act["door_id"]
                mode = act["mode"]
                if mode == "reset":
                    await db.execute(
                        "DELETE FROM card_door_access WHERE card_id = ? AND door_id = ?",
                        (card["id"], did)
                    )
                elif mode == "deny":
                    await _upsert_card_override(db, card["id"], did, None, False, ts)
                elif mode == "level":
                    await _upsert_card_override(db, card["id"], did, act["access_level"], True, ts)

    await db.commit()

    return {
        "message": "Edit jadwal massal berhasil diterapkan.",
        **plan["preview"],
    }


# ============================================
#  GET — Matriks Divisi x Pintu
# ============================================

@router.get("/matrix")
async def get_access_matrix(
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin']))
):
    """Ringkasan Matriks Divisi x Pintu untuk halaman Pintu & Akses."""
    ctx = await load_access_context(db)

    cur = await db.execute("SELECT * FROM cards WHERE is_active = 1 ORDER BY card_holder ASC")
    active_cards = [dict(r) for r in await cur.fetchall()]

    # Kumpulkan daftar divisi unik (dari cards aktif + division_door_access)
    div_display: dict[str, str] = {}
    has_no_division = False

    for c in active_cards:
        raw_div = (c.get("division") or "").strip()
        if not raw_div:
            has_no_division = True
        else:
            k = normalize_key(raw_div)
            if k not in div_display:
                div_display[k] = raw_div

    for (_, div_key), dr in ctx.division_rules.items():
        if div_key and div_key not in div_display:
            div_display[div_key] = dr["division"]

    doors_out = []
    for d in ctx.doors:
        doors_out.append({
            "id": d["id"],
            "name": d["name"],
            "esp_id": d.get("esp_id"),
            "access_mode": (d.get("access_mode") or "default").strip().lower(),
            "is_online": bool(d.get("is_online")),
            "valid_levels": ctx.get_valid_levels_for_door(d["id"]),
        })

    ordered_div_keys = sorted(div_display.keys(), key=lambda k: div_display[k].lower())
    divisions_out = []

    for div_key in ordered_div_keys:
        div_name = div_display[div_key]
        div_cards = [c for c in active_cards if normalize_key(c.get("division")) == div_key]
        admin_cnt = sum(1 for c in div_cards if is_admin_level(c.get("access_level")))
        non_admin = [c for c in div_cards if not is_admin_level(c.get("access_level"))]
        default_levels = sorted({(c.get("access_level") or "").strip() for c in non_admin if c.get("access_level")})

        cells = []
        for d in ctx.doors:
            did = d["id"]
            dr = ctx.division_rules.get((did, div_key))
            if dr is not None:
                rule_mode = "level" if dr["allowed"] else "deny"
                rule_level = dr.get("access_level") if dr["allowed"] else None
            else:
                rule_mode = "default"
                rule_level = None

            allowed_cnt = 0
            denied_cnt = 0
            manual_cnt = 0
            unscheduled_cnt = 0
            eff_levels = set()

            for c in non_admin:
                ev = ctx.evaluate_card_at_door(c, d)
                if ev["source"] == "manual":
                    manual_cnt += 1
                if ev["allowed"]:
                    allowed_cnt += 1
                    if ev["access_level"]:
                        eff_levels.add(ev["access_level"])
                    if ev["unscheduled_warning"]:
                        unscheduled_cnt += 1
                else:
                    denied_cnt += 1

            # Ringkasan teks untuk ditampilkan di sel matriks
            if rule_mode == "deny":
                summary = "Tidak ada akses"
            elif rule_mode == "level":
                # Cek apakah jadwal aturan divisi ini masih tertaut ke pintu ini
                has_any, rules = ctx.get_door_schedule_rules(rule_level, did)
                if has_any and not rules:
                    summary = f"Tidak ada akses ({rule_level} tidak di pintu ini)"
                else:
                    summary = rule_level or "-"
            else:
                if (d.get("access_mode") or "default").lower() == "restricted":
                    summary = "Terbatas (belum diatur)"
                elif not non_admin:
                    summary = "Bawaan"
                elif allowed_cnt == 0 and denied_cnt > 0:
                    summary = "Tidak ada akses"
                elif len(eff_levels) == 1:
                    summary = f"Bawaan: {next(iter(eff_levels))}"
                elif len(eff_levels) > 1:
                    summary = f"Bawaan ({len(eff_levels)} jadwal)"
                else:
                    summary = "Bawaan"

            cells.append({
                "door_id": did,
                "door_name": d["name"],
                "rule_mode": rule_mode,
                "rule_access_level": rule_level,
                "effective_summary": summary,
                "allowed_count": allowed_cnt,
                "denied_count": denied_cnt,
                "manual_count": manual_cnt,
                "unscheduled_count": unscheduled_cnt,
            })

        divisions_out.append({
            "division": div_name,
            "total_cards": len(div_cards),
            "non_admin_cards": len(non_admin),
            "admin_cards": admin_cnt,
            "default_levels": default_levels,
            "cells": cells,
        })

    # Tambahkan ringkasan karyawan tanpa divisi (jika ada)
    no_div_summary = None
    if has_no_division:
        nd_cards = [c for c in active_cards if not normalize_key(c.get("division"))]
        no_div_summary = {
            "total_cards": len(nd_cards),
            "admin_cards": sum(1 for c in nd_cards if is_admin_level(c.get("access_level"))),
            "non_admin_cards": sum(1 for c in nd_cards if not is_admin_level(c.get("access_level"))),
        }

    return {
        "doors": doors_out,
        "divisions": divisions_out,
        "no_division_summary": no_div_summary,
    }
