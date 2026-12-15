from fastapi import APIRouter, Depends
from datetime import datetime, timedelta
from typing import Optional
import aiosqlite
import hashlib
import json
import config
from auth import require_role

from database import get_db, now_local, WIB
from access_logic import (
    load_access_context,
    resolve_door,
    is_admin_level,
    is_within_schedule_rules,
    normalize_key,
)
from models import (
    EspTapRequest, EspTapResponse,
    EspHeartbeatRequest, EspDoorStatusRequest
)
from config import HEARTBEAT_TIMEOUT_SEC

MIN_VALID_EPOCH = 1_700_000_000
MAX_BACKDATE_SEC = 7 * 86400
MAX_FUTURE_SEC = 5 * 60

router = APIRouter(prefix="/api/esp", tags=["ESP32"])

# ============================================
#  Shared: WebSocket manager reference
# ============================================
# Akan di-inject dari main.py
ws_manager = None

def set_ws_manager(manager):
    global ws_manager
    ws_manager = manager

# ============================================
#  Register Mode & Pending Commands State (in-memory)
# ============================================
# Saat True, ESP32 akan masuk mode scan kartu
# untuk registrasi (bukan validasi akses)
_register_mode = False

# Antrean perintah remote (misal remote unlock) per ESP ID
_pending_commands = {}

def set_pending_command(esp_id: str, command: str):
    global _pending_commands
    if esp_id:
        _pending_commands[esp_id.strip().lower()] = command

@router.get("/pending-command")
async def get_pending_command(esp_id: str = "esp-01"):
    """ESP32 polling endpoint untuk cek apakah ada perintah tertunda (misal remote unlock)."""
    global _pending_commands
    cmd = _pending_commands.pop(esp_id.strip().lower(), "none")
    return {"command": cmd}

# ============================================
#  POST — Aktifkan mode register
# ============================================

@router.post("/register-mode")
async def activate_register_mode():
    """Aktifkan mode register. ESP32 akan scan kartu berikutnya untuk didaftarkan."""
    global _register_mode
    _register_mode = True
    return {"status": "ok", "mode": "register", "message": "ESP32 siap scan kartu baru"}

# ============================================
#  POST — Batalkan mode register
# ============================================

@router.post("/cancel-register")
async def cancel_register_mode():
    """Batalkan mode register, kembali ke mode normal."""
    global _register_mode
    _register_mode = False
    
    # Broadcast ke dashboard bahwa mode register dibatalkan
    if ws_manager:
        await ws_manager.broadcast({"type": "register_cancelled"})
    
    return {"status": "ok", "mode": "normal"}

# ============================================
#  GET — ESP32 cek mode saat ini
# ============================================

@router.get("/mode")
async def get_current_mode():
    """ESP32 polling endpoint untuk cek apakah sedang mode register."""
    return {"mode": "register" if _register_mode else "normal"}

# ============================================
#  POST — ESP32 kirim hasil scan registrasi
# ============================================

@router.post("/register-scan")
async def handle_register_scan(
    req: dict,
    db: aiosqlite.Connection = Depends(get_db)
):
    """ESP32 kirim UID kartu yang di-scan saat mode register."""
    global _register_mode
    uid = req.get("uid", "").upper()
    esp_id = req.get("esp_id", "")

    if not uid:
        return {"status": "error", "message": "UID kosong"}

    # Cek apakah kartu sudah terdaftar
    cursor = await db.execute("SELECT uid, card_holder, division FROM cards WHERE uid = ?", (uid,))
    existing = await cursor.fetchone()

    already_registered = False
    existing_holder = ""
    existing_division = ""
    if existing:
        already_registered = True
        existing_holder = existing["card_holder"]
        existing_division = (existing["division"] if "division" in existing.keys() else None) or ""

    # Matikan mode register (1 scan saja)
    _register_mode = False

    # Broadcast UID ke dashboard via WebSocket
    if ws_manager:
        await ws_manager.broadcast({
            "type": "register_scan",
            "uid": uid,
            "already_registered": already_registered,
            "existing_holder": existing_holder,
            "existing_division": existing_division
        })

    return {
        "status": "ok",
        "uid": uid,
        "already_registered": already_registered
    }

# ============================================
#  GET — Whitelist + Schedules untuk ESP32
# ============================================

async def _build_whitelist_payload(db: aiosqlite.Connection, door: Optional[dict] = None) -> dict:
    """
    Bangun payload whitelist kompak khusus untuk 1 pintu (door) beserta hash versi deterministik.
    - Admin selalu disertakan (24/7 semua pintu).
    - Kartu yang tidak berhak masuk di pintu ini (no_door_access) TIDAK dikirim ke ESP32.
    - Hanya rule jadwal yang berlaku dan dipakai di pintu ini yang dikirim (hemat RAM/NVS ESP32).
    - Nama level non-admin dipetakan ke kode singkat deterministik ("S1", "S2", ...) per pintu.
    """
    ctx = await load_access_context(db)

    cursor = await db.execute(
        """SELECT id, uid, card_holder, division, access_level, is_active FROM cards
           WHERE is_active = 1 AND uid IS NOT NULL AND TRIM(uid) != ''
           ORDER BY uid ASC"""
    )
    card_rows = [dict(r) for r in await cursor.fetchall()]

    allowed_cards: list[tuple[str, str, list[dict]]] = []
    if door is not None:
        for crow in card_rows:
            ev = ctx.evaluate_card_at_door(crow, door)
            if not ev["allowed"]:
                continue
            eff_level = (ev["access_level"] or crow["access_level"] or "").strip()
            allowed_cards.append((crow["uid"], eff_level, ev["matching_rules"]))
    else:
        # Fallback jika ESP32 belum terdaftar di tabel doors
        for crow in card_rows:
            lvl = (crow["access_level"] or "").strip()
            if is_admin_level(lvl):
                allowed_cards.append((crow["uid"], "admin", []))
            else:
                has_any, rules = ctx.get_door_schedule_rules(lvl, None)
                if has_any and not rules:
                    continue
                allowed_cards.append((crow["uid"], lvl, rules))

    # Kumpulkan hanya level non-admin yang benar-benar dipakai di pintu ini
    used_levels_map: dict[str, list[dict]] = {}
    for _, eff_lvl, rules in allowed_cards:
        key = normalize_key(eff_lvl)
        if not key or key == "admin":
            continue
        if key not in used_levels_map:
            used_levels_map[key] = rules

    unique_levels = sorted(used_levels_map.keys())
    level_alias = {"admin": "admin"}
    for idx, lvl_key in enumerate(unique_levels, start=1):
        level_alias[lvl_key] = f"S{idx}"

    def _to_esp_level(raw_level: str) -> str:
        key = normalize_key(raw_level)
        return level_alias.get(key, "S0")

    cards = [
        {
            "uid": uid,
            "access_level": _to_esp_level(eff_lvl),
            "is_active": True
        }
        for uid, eff_lvl, _ in allowed_cards
    ]

    # Kumpulkan rule jadwal unik untuk pintu ini secara deterministik
    schedules_raw = []
    for lvl_key in unique_levels:
        alias = level_alias[lvl_key]
        for rule in used_levels_map[lvl_key]:
            schedules_raw.append({
                "access_level": alias,
                "days": rule["days"],
                "time_start": rule["time_start"],
                "time_end": rule["time_end"],
                "is_active": True
            })

    schedules = sorted(
        schedules_raw,
        key=lambda r: (r["access_level"], r["days"], r["time_start"], r["time_end"])
    )

    canonical = json.dumps({"cards": cards, "schedules": schedules}, sort_keys=True, separators=(",", ":"))
    version = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:12]

    return {"version": version, "cards": cards, "schedules": schedules}


@router.get("/whitelist")
async def get_whitelist(
    esp_id: str = "esp-01",
    db: aiosqlite.Connection = Depends(get_db)
):
    """ESP32 ambil daftar kartu aktif & jadwal khusus untuk pintu (esp_id) tersebut + hash versi."""
    door = await resolve_door(db, esp_id=esp_id)
    return await _build_whitelist_payload(db, door)

# ============================================
#  POST — Tap event dari ESP32
# ============================================

@router.post("/tap", response_model=EspTapResponse)
async def handle_tap(
    tap: EspTapRequest,
    db: aiosqlite.Connection = Depends(get_db)
):
    """
    ESP32 kirim tap event.
    - Jika validated_locally=false → server validasi per pintu & arah, lalu respond grant/deny
    - Jika validated_locally=true → ESP sudah validasi (offline/push button/exit local-first), server simpan log akurat
    """
    uid = tap.uid.upper()
    direction = _resolve_direction(tap, uid)
    event_id = (tap.event_id or "").strip() or None

    # Idempotensi: jika event_id sudah pernah tersimpan, balas 200 tanpa insert/broadcast ulang
    if event_id:
        cur_dup = await db.execute(
            "SELECT status, denied_reason, card_holder FROM access_logs WHERE event_id = ?",
            (event_id,)
        )
        dup_row = await cur_dup.fetchone()
        if dup_row:
            if tap.validated_locally:
                resp_action = dup_row["status"] or "deny"
            else:
                resp_action = "grant" if dup_row["status"] == "granted" else "deny"
            return EspTapResponse(
                action=resp_action,
                reason=dup_row["denied_reason"] or "",
                card_holder=dup_row["card_holder"] or ""
            )

    door = await resolve_door(db, esp_id=tap.esp_id, door_name=tap.door_name)
    door_id = door["id"] if door else None
    door_display_name = (door["name"] if door else None) or tap.door_name
    ts_str, recv_str, is_late = _resolve_tap_timestamps(tap)

    # Jika ESP sudah validasi sendiri (offline mode / push button / exit local-first), simpan log
    if tap.validated_locally:
        card_holder = None
        division = None
        real_access_level = tap.access_level
        log_reason = tap.reason
        log_status = (tap.status or "denied").strip().lower()

        if uid == "BUTTON" or (tap.reason or "").strip().lower() == "manual_unlock":
            card_holder = "Push Button (Tombol Keluar)"
            division = "Tombol Fisik"
            real_access_level = "Manual"
        else:
            cursor = await db.execute(
                "SELECT * FROM cards WHERE uid = ?", (uid,)
            )
            row = await cursor.fetchone()
            if row:
                card_dict = dict(row)
                card_holder = card_dict["card_holder"]
                division = card_dict.get("division")
                real_access_level = card_dict["access_level"]
                is_card_active = bool(card_dict.get("is_active", 1))

                if door is not None:
                    ctx = await load_access_context(db)
                    ev = ctx.evaluate_card_at_door(card_dict, door)
                    if ev["access_level"]:
                        real_access_level = ev["access_level"]
                    if (log_reason or "").strip().lower() == "unregistered":
                        if not is_card_active:
                            log_reason = "blocked"
                        elif not ev["allowed"]:
                            log_reason = "no_door_access"
                elif (log_reason or "").strip().lower() == "unregistered" and not is_card_active:
                    log_reason = "blocked"

        clean_reason = (log_reason or "").strip() or None
        log_id = await _save_log(
            db, uid, card_holder, division, real_access_level, log_status, clean_reason,
            door_display_name, door_id,
            direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
        )

        if log_id is not None:
            # Update last_activity pada pintu
            if door_id is not None:
                await db.execute("UPDATE doors SET last_activity = ? WHERE id = ?", (recv_str, door_id))
            else:
                await db.execute("UPDATE doors SET last_activity = ? WHERE esp_id = ?", (recv_str, tap.esp_id))
            await db.commit()

            # Push ke WebSocket
            await _broadcast_tap(
                uid, card_holder, division, log_status, clean_reason or "",
                door_display_name, door_id,
                direction=direction, timestamp=ts_str, received_at=recv_str,
                late=is_late, log_id=log_id, event_id=event_id
            )

        return EspTapResponse(action=tap.status or "deny", reason=clean_reason or "", card_holder=card_holder or "")

    # === Server validasi (Real-time Online) ===

    # 1. Cek apakah kartu terdaftar
    cursor = await db.execute(
        "SELECT * FROM cards WHERE uid = ?", (uid,)
    )
    card_row = await cursor.fetchone()

    if not card_row:
        log_id = await _save_log(
            db, uid, None, None, None, "denied", "unregistered", door_display_name, door_id,
            direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
        )
        if log_id is not None:
            await _broadcast_tap(
                uid, None, None, "denied", "unregistered", door_display_name, door_id,
                direction=direction, timestamp=ts_str, received_at=recv_str,
                late=False, log_id=log_id, event_id=event_id
            )
        return EspTapResponse(action="deny", reason="unregistered")

    card = dict(card_row)
    card_holder = card["card_holder"]
    division = card.get("division")
    base_access_level = card["access_level"]

    # 2. Cek apakah kartu aktif
    if not card["is_active"]:
        log_id = await _save_log(
            db, uid, card_holder, division, base_access_level, "denied", "blocked", door_display_name, door_id,
            direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
        )
        if log_id is not None:
            await _broadcast_tap(
                uid, card_holder, division, "denied", "blocked", door_display_name, door_id,
                direction=direction, timestamp=ts_str, received_at=recv_str,
                late=False, log_id=log_id, event_id=event_id
            )
        return EspTapResponse(action="deny", reason="blocked", card_holder=card_holder)

    # 3. Evaluasi akses per pintu & arah
    ctx = await load_access_context(db)
    effective_level = base_access_level

    if direction == "out":
        # Arah KELUAR: skip no_door_access (D2); cek jadwal hanya jika EXIT_REQUIRE_SCHEDULE aktif (D1)
        ev = ctx.evaluate_card_at_door(card, door) if door is not None else None
        if ev and ev["access_level"]:
            effective_level = ev["access_level"]

        if config.EXIT_REQUIRE_SCHEDULE:
            is_admin = (ev is not None and ev["source"] == "admin") or is_admin_level(effective_level)
            if not is_admin:
                if ev is not None and ev["allowed"]:
                    has_any = ev["has_any_active_rule"]
                    rules = ev["matching_rules"]
                else:
                    rules = ctx.active_rules_by_level.get(normalize_key(effective_level), [])
                    has_any = bool(rules)

                if has_any and not is_within_schedule_rules(rules):
                    log_id = await _save_log(
                        db, uid, card_holder, division, effective_level, "denied", "out_of_schedule",
                        door_display_name, door_id,
                        direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
                    )
                    if log_id is not None:
                        await _broadcast_tap(
                            uid, card_holder, division, "denied", "out_of_schedule",
                            door_display_name, door_id,
                            direction=direction, timestamp=ts_str, received_at=recv_str,
                            late=False, log_id=log_id, event_id=event_id
                        )
                    return EspTapResponse(action="deny", reason="out_of_schedule", card_holder=card_holder)
    else:
        # Arah MASUK: Admin 24/7 semua pintu; non-admin cek manual -> divisi -> bawaan -> tautan jadwal
        if door is not None:
            ev = ctx.evaluate_card_at_door(card, door)
            effective_level = ev["access_level"] or base_access_level

            if not ev["allowed"]:
                reason = ev["reason"] or "no_door_access"
                log_id = await _save_log(
                    db, uid, card_holder, division, effective_level, "denied", reason,
                    door_display_name, door_id,
                    direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
                )
                if log_id is not None:
                    await _broadcast_tap(
                        uid, card_holder, division, "denied", reason, door_display_name, door_id,
                        direction=direction, timestamp=ts_str, received_at=recv_str,
                        late=False, log_id=log_id, event_id=event_id
                    )
                return EspTapResponse(action="deny", reason=reason, card_holder=card_holder)

            if ev["source"] != "admin" and not is_admin_level(effective_level):
                if ev["has_any_active_rule"] and not is_within_schedule_rules(ev["matching_rules"]):
                    log_id = await _save_log(
                        db, uid, card_holder, division, effective_level, "denied", "out_of_schedule",
                        door_display_name, door_id,
                        direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
                    )
                    if log_id is not None:
                        await _broadcast_tap(
                            uid, card_holder, division, "denied", "out_of_schedule",
                            door_display_name, door_id,
                            direction=direction, timestamp=ts_str, received_at=recv_str,
                            late=False, log_id=log_id, event_id=event_id
                        )
                    return EspTapResponse(action="deny", reason="out_of_schedule", card_holder=card_holder)
        else:
            # Fallback jika ESP32 belum terdaftar di tabel doors
            if not is_admin_level(base_access_level):
                has_any, rules = ctx.get_door_schedule_rules(base_access_level, None)
                if has_any and not rules:
                    log_id = await _save_log(
                        db, uid, card_holder, division, base_access_level, "denied", "no_door_access",
                        door_display_name, door_id,
                        direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
                    )
                    if log_id is not None:
                        await _broadcast_tap(
                            uid, card_holder, division, "denied", "no_door_access",
                            door_display_name, door_id,
                            direction=direction, timestamp=ts_str, received_at=recv_str,
                            late=False, log_id=log_id, event_id=event_id
                        )
                    return EspTapResponse(action="deny", reason="no_door_access", card_holder=card_holder)
                if has_any and not is_within_schedule_rules(rules):
                    log_id = await _save_log(
                        db, uid, card_holder, division, base_access_level, "denied", "out_of_schedule",
                        door_display_name, door_id,
                        direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
                    )
                    if log_id is not None:
                        await _broadcast_tap(
                            uid, card_holder, division, "denied", "out_of_schedule",
                            door_display_name, door_id,
                            direction=direction, timestamp=ts_str, received_at=recv_str,
                            late=False, log_id=log_id, event_id=event_id
                        )
                    return EspTapResponse(action="deny", reason="out_of_schedule", card_holder=card_holder)

    # 4. Granted!
    log_id = await _save_log(
        db, uid, card_holder, division, effective_level, "granted", None, door_display_name, door_id,
        direction=direction, timestamp=ts_str, received_at=recv_str, event_id=event_id
    )
    if log_id is not None:
        await _broadcast_tap(
            uid, card_holder, division, "granted", "", door_display_name, door_id,
            direction=direction, timestamp=ts_str, received_at=recv_str,
            late=False, log_id=log_id, event_id=event_id
        )

        # Update last_activity di door
        if door_id is not None:
            await db.execute("UPDATE doors SET last_activity = ? WHERE id = ?", (recv_str, door_id))
        else:
            await db.execute("UPDATE doors SET last_activity = ? WHERE esp_id = ?", (recv_str, tap.esp_id))
        await db.commit()

    return EspTapResponse(action="grant", card_holder=card_holder)

# ============================================
#  POST — Heartbeat dari ESP32
# ============================================

@router.post("/heartbeat")
async def handle_heartbeat(
    hb: EspHeartbeatRequest,
    db: aiosqlite.Connection = Depends(get_db)
):
    """ESP32 kirim heartbeat periodik."""
    # Cek door record berdasarkan mac_address atau esp_id
    existing = None
    if hb.mac_address:
        cursor = await db.execute("SELECT id, name FROM doors WHERE mac_address = ?", (hb.mac_address,))
        existing = await cursor.fetchone()

    if not existing:
        cursor = await db.execute("SELECT id, name FROM doors WHERE esp_id = ?", (hb.esp_id,))
        existing = await cursor.fetchone()

    exit_reader_val = (1 if hb.exit_reader else 0) if hb.exit_reader is not None else None
    clean_ip = (hb.ip_address or "").strip() or None
    if clean_ip == "0.0.0.0":
        clean_ip = None

    if existing:
        await db.execute(
            """UPDATE doors SET
                esp_id = ?, mac_address = COALESCE(?, mac_address),
                ip_address = COALESCE(?, ip_address),
                current_state = ?, is_online = 1, wifi_rssi = ?,
                uptime = ?, free_heap = ?, max_alloc_heap = ?,
                exit_reader = COALESCE(?, exit_reader),
                reader_out_idle_s = COALESCE(?, reader_out_idle_s),
                last_heartbeat = ?
               WHERE id = ?""",
            (
                hb.esp_id, hb.mac_address, clean_ip, hb.door_state, hb.wifi_rssi,
                hb.uptime, hb.free_heap, hb.max_alloc_heap,
                exit_reader_val, hb.reader_out_idle_s,
                now_local(), existing["id"]
            )
        )
    else:
        # Cegah bentrok nama jika dua ESP menggunakan DOOR_NAME default yang sama
        door_name = hb.door_name
        name_check = await db.execute("SELECT id FROM doors WHERE name = ?", (door_name,))
        if await name_check.fetchone():
            door_name = f"{hb.door_name} ({hb.esp_id})"

        await db.execute(
            """INSERT INTO doors (name, esp_id, mac_address, ip_address, current_state, is_online, wifi_rssi, uptime, free_heap, max_alloc_heap, exit_reader, reader_out_idle_s, last_heartbeat)
               VALUES (?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?)""",
            (
                door_name, hb.esp_id, hb.mac_address, clean_ip, hb.door_state, hb.wifi_rssi,
                hb.uptime, hb.free_heap, hb.max_alloc_heap,
                exit_reader_val, hb.reader_out_idle_s, now_local()
            )
        )

    await db.commit()

    # Log diagnostik pulsa Wiegand ke terminal server (memudahkan debug lapangan tanpa USB Serial)
    if any(v is not None for v in (hb.pulse_in_us, hb.pulse_out_us, hb.rej_in, hb.rej_out, hb.bad_in, hb.bad_out)):
        print(
            f"[Wiegand Diag] {hb.esp_id} ({hb.door_name}) | "
            f"IN: pulse={hb.pulse_in_us or 0}us rej={hb.rej_in or 0} bad={hb.bad_in or 0} | "
            f"OUT: pulse={hb.pulse_out_us or 0}us rej={hb.rej_out or 0} bad={hb.bad_out or 0}"
        )

    # Push status ke WebSocket
    if ws_manager:
        await ws_manager.broadcast({
            "type": "heartbeat",
            "esp_id": hb.esp_id,
            "ip_address": clean_ip,
            "door_name": hb.door_name,
            "door_state": hb.door_state,
            "is_online": True,
            "wifi_rssi": hb.wifi_rssi,
            "uptime": hb.uptime,
            "free_heap": hb.free_heap,
            "max_alloc_heap": hb.max_alloc_heap,
            "exit_reader": hb.exit_reader,
            "reader_out_idle_s": hb.reader_out_idle_s,
        })

    # Hitung hash versi whitelist terbaru khusus untuk pintu ini agar ESP32 hanya sync jika pintunya berubah
    door_row = await resolve_door(db, esp_id=hb.esp_id)
    wl_payload = await _build_whitelist_payload(db, door_row)

    return {"status": "ok", "whitelist_version": wl_payload["version"]}

# ============================================
#  POST — Door status update
# ============================================

@router.post("/door-status")
async def handle_door_status(
    req: EspDoorStatusRequest,
    db: aiosqlite.Connection = Depends(get_db)
):
    """ESP32 update status pintu secara real-time (locked/unlocked)."""
    state_clean = (req.state or "locked").strip().lower()
    await db.execute(
        "UPDATE doors SET current_state = ?, is_online = 1, last_activity = ?, last_heartbeat = ? WHERE esp_id = ?",
        (state_clean, now_local(), now_local(), req.esp_id)
    )
    await db.commit()

    # Sinkronkan timer fallback auto-relock di doors router
    from routers import doors as doors_router
    if state_clean == "locked":
        doors_router.cancel_auto_relock(req.esp_id)
    elif state_clean == "unlocked":
        cur = await db.execute("SELECT id FROM doors WHERE esp_id = ?", (req.esp_id,))
        drow = await cur.fetchone()
        if drow:
            # Safety net 15 detik jika ESP32 mendadak mati di tengah kondisi unlocked
            doors_router.schedule_auto_relock(drow["id"], req.esp_id, 15.0)

    # Push ke WebSocket
    if ws_manager:
        await ws_manager.broadcast({
            "type": "door_status",
            "esp_id": req.esp_id,
            "state": state_clean
        })

    return {"status": "ok"}

# ============================================
#  Private Helpers
# ============================================

def _resolve_direction(tap: EspTapRequest, uid: str) -> str:
    """
    Normalisasi arah tap:
    - 'in' / 'out' (case-insensitive) -> pakai apa adanya.
    - Kosong / tidak dikenal (firmware lama):
      - BUTTON / manual_unlock -> 'out'
      - kartu biasa -> 'in'
    """
    raw = (tap.direction or "").strip().lower()
    if raw in ("in", "out"):
        return raw
    if uid == "BUTTON" or (tap.reason or "").strip().lower() == "manual_unlock":
        return "out"
    return "in"


def _resolve_tap_timestamps(tap: EspTapRequest) -> tuple[str, str, bool]:
    """
    Kembalikan (timestamp_str, received_at_str, is_late) dalam WIB.
    Untuk validated_locally=True: pakai tapped_at (UTC->WIB) atau age_sec,
    dengan validasi rentang [now - 7 hari, now + 5 menit].
    """
    now_dt = datetime.now(WIB)
    received_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")

    if not tap.validated_locally:
        return received_str, received_str, False

    ts_dt = now_dt
    if tap.tapped_at is not None and tap.tapped_at > MIN_VALID_EPOCH:
        try:
            candidate = datetime.fromtimestamp(tap.tapped_at, WIB)
        except (OSError, OverflowError, ValueError):
            candidate = None
        if candidate is not None:
            min_dt = now_dt - timedelta(seconds=MAX_BACKDATE_SEC)
            max_dt = now_dt + timedelta(seconds=MAX_FUTURE_SEC)
            if min_dt <= candidate <= max_dt:
                ts_dt = candidate
    elif tap.age_sec is not None and 0 <= tap.age_sec <= MAX_BACKDATE_SEC:
        ts_dt = now_dt - timedelta(seconds=tap.age_sec)

    ts_str = ts_dt.strftime("%Y-%m-%d %H:%M:%S")
    is_late = (now_dt - ts_dt).total_seconds() > 60
    return ts_str, received_str, is_late


async def _save_log(
    db,
    uid,
    card_holder,
    division,
    access_level,
    status,
    reason,
    door_name,
    door_id=None,
    *,
    direction=None,
    timestamp=None,
    received_at=None,
    event_id=None,
) -> Optional[int]:
    """Simpan log akses ke database dengan timestamp WIB. Kembalikan ID baris, atau None jika event_id duplikat."""
    recv = received_at or now_local()
    ts = timestamp or recv
    try:
        cursor = await db.execute(
            """INSERT INTO access_logs
               (uid, card_holder, division, access_level, status, denied_reason,
                door_name, door_id, direction, timestamp, received_at, event_id)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                uid, card_holder, division, access_level, status, reason,
                door_name, door_id, direction, ts, recv, event_id
            )
        )
        log_id = cursor.lastrowid
        await db.commit()
        return log_id
    except aiosqlite.IntegrityError:
        if event_id:
            await db.rollback()
            return None
        raise


async def _check_schedule(db, access_level, door_id=None):
    """Cek apakah waktu sekarang ada dalam jadwal untuk access level tertentu (opsional per pintu)."""
    ctx = await load_access_context(db)
    has_any, rules = ctx.get_door_schedule_rules(access_level, door_id)
    if not has_any:
        return True
    if not rules:
        return False
    return is_within_schedule_rules(rules)


async def _broadcast_tap(
    uid,
    card_holder,
    division,
    status,
    reason,
    door_name,
    door_id=None,
    *,
    direction=None,
    timestamp=None,
    received_at=None,
    late=False,
    log_id=None,
    event_id=None,
):
    """Broadcast tap event ke WebSocket."""
    if ws_manager:
        holder_label = card_holder or "Unknown"
        recv = received_at or now_local()
        ts = timestamp or recv
        await ws_manager.broadcast({
            "type": "tap",
            "id": log_id,
            "event_id": event_id,
            "uid": uid,
            "card_holder": holder_label,
            "employee_name": holder_label,
            "division": division or "",
            "status": status,
            "reason": reason,
            "door_name": door_name,
            "door_id": door_id,
            "direction": direction,
            "timestamp": ts,
            "received_at": recv,
            "late": bool(late),
        })
