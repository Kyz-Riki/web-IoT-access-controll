from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Depends
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, Response
from contextlib import asynccontextmanager
from datetime import datetime
from typing import List
import json
import aiosqlite

from config import HOST, PORT, HEARTBEAT_TIMEOUT_SEC
from database import init_db, get_db, WIB
from auth import require_role

# Import routers
from routers import cards, logs, schedules, doors, esp, auth, users, access
from access_logic import load_access_context

# ============================================
#  WebSocket Manager (real-time push ke dashboard)
# ============================================
class WebSocketManager:
    def __init__(self):
        self.active_connections: List[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        print(f"[WS] Client terhubung. Total: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        if websocket in self.active_connections:
            self.active_connections.remove(websocket)
        print(f"[WS] Client terputus. Total: {len(self.active_connections)}")

    async def broadcast(self, data: dict):
        """Kirim data ke semua client WebSocket yang terhubung."""
        message = json.dumps(data, default=str)
        disconnected = []
        for connection in self.active_connections:
            try:
                await connection.send_text(message)
            except Exception:
                disconnected.append(connection)
        for conn in disconnected:
            if conn in self.active_connections:
                self.active_connections.remove(conn)

ws_manager = WebSocketManager()

# ============================================
#  App Lifecycle
# ============================================
@asynccontextmanager
async def lifespan(app: FastAPI):
    """Startup & shutdown events."""
    # Startup
    await init_db()
    esp.set_ws_manager(ws_manager)
    print("=========================================")
    print("  IoT RFID Door Access Control — Server")
    print(f"  Running on http://{HOST}:{PORT}")
    print("  Docs: http://localhost:8000/docs")
    print("=========================================")
    yield
    # Shutdown
    print("[Server] Shutting down...")

# ============================================
#  FastAPI App
# ============================================
app = FastAPI(
    title="IoT RFID Door Access Control",
    description="Backend API untuk sistem kontrol akses pintu berbasis RFID",
    version="1.0.0",
    lifespan=lifespan
)

# Register routers
app.include_router(auth.router)
app.include_router(users.router)
app.include_router(cards.router)
app.include_router(logs.router)
app.include_router(schedules.router)
app.include_router(doors.router)
app.include_router(access.router)
app.include_router(esp.router)

# Tangani request favicon.ico dari browser (supaya tidak 404)
@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return Response(status_code=204)

# ============================================
#  WebSocket endpoint
# ============================================
@app.websocket("/ws/live")
async def websocket_endpoint(websocket: WebSocket):
    await ws_manager.connect(websocket)
    try:
        while True:
            # Keep connection alive, tunggu message dari client (jika ada)
            data = await websocket.receive_text()
            # Client bisa kirim ping
            if data == "ping":
                await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)

# ============================================
#  Dashboard Stats API
# ============================================
@app.get("/api/dashboard/stats", tags=["Dashboard"])
async def get_dashboard_stats(
    db: aiosqlite.Connection = Depends(get_db),
    current_user = Depends(require_role(['owner', 'admin', 'viewer']))
):
    """Statistik untuk halaman home dashboard."""
    today = datetime.now(WIB).strftime("%Y-%m-%d")

    # Total tap hari ini
    cursor = await db.execute(
        "SELECT COUNT(*) as total FROM access_logs WHERE DATE(timestamp) = ?", (today,)
    )
    total_taps = (await cursor.fetchone())["total"]

    # Granted hari ini
    cursor = await db.execute(
        "SELECT COUNT(*) as total FROM access_logs WHERE DATE(timestamp) = ? AND status = 'granted'", (today,)
    )
    granted = (await cursor.fetchone())["total"]

    # Denied hari ini
    cursor = await db.execute(
        "SELECT COUNT(*) as total FROM access_logs WHERE DATE(timestamp) = ? AND status = 'denied'", (today,)
    )
    denied = (await cursor.fetchone())["total"]

    # Masuk (granted) hari ini
    cursor = await db.execute(
        "SELECT COUNT(*) as total FROM access_logs WHERE DATE(timestamp) = ? AND status = 'granted' AND direction = 'in'",
        (today,)
    )
    entries_today = (await cursor.fetchone())["total"]

    # Keluar (granted) hari ini
    cursor = await db.execute(
        "SELECT COUNT(*) as total FROM access_logs WHERE DATE(timestamp) = ? AND status = 'granted' AND direction = 'out'",
        (today,)
    )
    exits_today = (await cursor.fetchone())["total"]

    # Total kartu fisik (sudah memiliki UID)
    cursor = await db.execute("SELECT COUNT(*) as total FROM cards WHERE uid IS NOT NULL AND TRIM(uid) != ''")
    total_cards = (await cursor.fetchone())["total"]

    # Kartu aktif (sudah memiliki UID)
    cursor = await db.execute("SELECT COUNT(*) as total FROM cards WHERE uid IS NOT NULL AND TRIM(uid) != '' AND is_active = 1")
    active_cards = (await cursor.fetchone())["total"]

    # Karyawan belum memiliki kartu (UID kosong)
    cursor = await db.execute("SELECT COUNT(*) as total FROM cards WHERE uid IS NULL OR TRIM(uid) = ''")
    unassigned_cards = (await cursor.fetchone())["total"]

    # 5 log terakhir
    cursor = await db.execute(
        "SELECT * FROM access_logs ORDER BY timestamp DESC, id DESC LIMIT 5"
    )
    recent_rows = await cursor.fetchall()
    recent_logs = []
    for row in recent_rows:
        row_keys = row.keys()
        is_btn = (row["uid"] or "").upper() == "BUTTON" or (row["denied_reason"] or "").lower() == "manual_unlock"
        holder = row["card_holder"] or ("Push Button (Tombol Keluar)" if is_btn else "Unknown")
        div = (row["division"] if "division" in row_keys else None) or ("Tombol Fisik" if is_btn else "")
        recent_logs.append({
            "id": row["id"],
            "event_id": row["event_id"] if "event_id" in row_keys else None,
            "uid": row["uid"],
            "card_holder": holder,
            "employee_name": holder,
            "division": div,
            "status": row["status"],
            "denied_reason": row["denied_reason"],
            "door_name": row["door_name"],
            "door_id": row["door_id"] if "door_id" in row_keys else None,
            "direction": row["direction"] if "direction" in row_keys else None,
            "timestamp": row["timestamp"],
            "received_at": row["received_at"] if "received_at" in row_keys else None,
        })

    # Status door
    cursor = await db.execute("SELECT * FROM doors")
    door_rows = await cursor.fetchall()
    doors_status = []
    for row in door_rows:
        is_online = False
        if row["last_heartbeat"]:
            try:
                last_hb = datetime.fromisoformat(row["last_heartbeat"])
                now_wib = datetime.now(WIB).replace(tzinfo=None)
                diff = (now_wib - last_hb).total_seconds()
                is_online = diff < HEARTBEAT_TIMEOUT_SEC
            except (ValueError, TypeError):
                is_online = False

            # Update status online & reset current_state di DB jika berubah jadi offline
            if not is_online and (row["is_online"] or row["current_state"] != "locked"):
                await db.execute(
                    "UPDATE doors SET is_online = 0, current_state = 'locked' WHERE id = ?", (row["id"],)
                )
                await db.commit()

        effective_state = row["current_state"] if is_online else "locked"

        door_keys = row.keys()
        exit_reader_raw = row["exit_reader"] if "exit_reader" in door_keys else None
        doors_status.append({
            "id": row["id"],
            "name": row["name"],
            "esp_id": row["esp_id"],
            "mac_address": row["mac_address"] if "mac_address" in door_keys else None,
            "ip_address": row["ip_address"] if "ip_address" in door_keys else None,
            "current_state": effective_state,
            "is_online": is_online,
            "wifi_rssi": row["wifi_rssi"],
            "uptime": row["uptime"],
            "free_heap": row["free_heap"] if "free_heap" in door_keys else None,
            "max_alloc_heap": row["max_alloc_heap"] if "max_alloc_heap" in door_keys else None,
            "exit_reader": bool(exit_reader_raw) if exit_reader_raw is not None else None,
            "reader_out_idle_s": row["reader_out_idle_s"] if "reader_out_idle_s" in door_keys else None,
            "last_heartbeat": row["last_heartbeat"],
            "last_activity": row["last_activity"]
        })

    return {
        "total_taps_today": total_taps,
        "granted_today": granted,
        "denied_today": denied,
        "entries_today": entries_today,
        "exits_today": exits_today,
        "total_cards": total_cards,
        "active_cards": active_cards,
        "unassigned_cards": unassigned_cards,
        "recent_logs": recent_logs,
        "doors": doors_status
    }

# ============================================
#  Serve Frontend (static files)
# ============================================

# Mount static files (CSS, JS)
app.mount("/static", StaticFiles(directory="static"), name="static")

# Serve HTML pages
@app.get("/login", tags=["Frontend"])
async def serve_login():
    return FileResponse("static/login.html")

@app.get("/users", tags=["Frontend"])
async def serve_users():
    return FileResponse("static/users.html")

@app.get("/", tags=["Frontend"])
async def serve_home():
    return FileResponse("static/index.html")

@app.get("/cards", tags=["Frontend"])
async def serve_cards():
    return FileResponse("static/cards.html")

@app.get("/logs", tags=["Frontend"])
async def serve_logs():
    return FileResponse("static/logs.html")

@app.get("/schedules", tags=["Frontend"])
async def serve_schedule():
    return FileResponse("static/schedule.html")

# ============================================
#  Run with: uvicorn main:app --host 0.0.0.0 --port 8000 --reload
# ============================================

if __name__ == "__main__":
    import uvicorn
    uvicorn.run("main:app", host=HOST, port=PORT, reload=True)
