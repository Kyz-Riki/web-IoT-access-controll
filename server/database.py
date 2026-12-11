import aiosqlite
import os
from datetime import datetime, timezone, timedelta
from config import DATABASE_PATH, DEFAULT_OWNER_USER, DEFAULT_OWNER_PASS
import bcrypt

# ============================================
#  Timezone Helper — WIB (UTC+7)
# ============================================

WIB = timezone(timedelta(hours=7))

def now_local() -> str:
    """Dapatkan waktu sekarang dalam WIB, format ISO untuk SQLite."""
    return datetime.now(WIB).strftime("%Y-%m-%d %H:%M:%S")

# ============================================
#  Database Initialization
# ============================================

async def get_db() -> aiosqlite.Connection:
    """Dapatkan koneksi database. Digunakan sebagai FastAPI dependency."""
    db = await aiosqlite.connect(DATABASE_PATH)
    await db.execute("PRAGMA journal_mode=WAL;")
    await db.execute("PRAGMA synchronous=NORMAL;")
    db.row_factory = aiosqlite.Row  # Agar bisa akses kolom by name
    try:
        yield db
    finally:
        await db.close()


async def init_db():
    """Buat tabel-tabel jika belum ada."""
    os.makedirs(os.path.dirname(DATABASE_PATH) or ".", exist_ok=True)

    async with aiosqlite.connect(DATABASE_PATH) as db:
        await db.execute("PRAGMA journal_mode=WAL;")
        await db.execute("PRAGMA synchronous=NORMAL;")
        await db.executescript("""
            -- Daftar kartu RFID & karyawan terdaftar (uid boleh NULL jika hasil import belum di-tap)
            CREATE TABLE IF NOT EXISTS cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT UNIQUE,
                card_holder TEXT NOT NULL,
                division TEXT,
                access_level TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );

            -- Log setiap tap kartu
            CREATE TABLE IF NOT EXISTS access_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                uid TEXT NOT NULL,
                card_holder TEXT,
                division TEXT,
                access_level TEXT,
                status TEXT NOT NULL,
                denied_reason TEXT,
                door_name TEXT DEFAULT 'Pintu Utama',
                door_id INTEGER,
                direction TEXT,
                timestamp DATETIME NOT NULL,
                received_at DATETIME,
                event_id TEXT
            );

            -- Rule jadwal akses per access level
            CREATE TABLE IF NOT EXISTS schedules (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                access_level TEXT NOT NULL,
                days TEXT NOT NULL,
                time_start TEXT NOT NULL,
                time_end TEXT NOT NULL,
                is_active INTEGER NOT NULL DEFAULT 1,
                door_scope TEXT NOT NULL DEFAULT 'all',
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );

            -- Relasi jadwal <-> pintu (berlaku jika schedules.door_scope = 'selected')
            CREATE TABLE IF NOT EXISTS schedule_doors (
                schedule_id INTEGER NOT NULL,
                door_id INTEGER NOT NULL,
                UNIQUE(schedule_id, door_id)
            );

            -- Aturan akses per divisi per pintu (hasil Edit Jadwal Massal / Matriks)
            CREATE TABLE IF NOT EXISTS division_door_access (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                door_id INTEGER NOT NULL,
                division TEXT NOT NULL,
                access_level TEXT,
                allowed INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );

            -- Override akses manual per karyawan per pintu
            CREATE TABLE IF NOT EXISTS card_door_access (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                card_id INTEGER NOT NULL,
                door_id INTEGER NOT NULL,
                access_level TEXT,
                allowed INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL,
                UNIQUE(card_id, door_id)
            );

            -- Data pintu & status ESP32
            CREATE TABLE IF NOT EXISTS doors (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT UNIQUE NOT NULL,
                esp_id TEXT UNIQUE,
                current_state TEXT NOT NULL DEFAULT 'locked',
                access_mode TEXT NOT NULL DEFAULT 'default',
                is_online INTEGER NOT NULL DEFAULT 0,
                wifi_rssi INTEGER,
                uptime INTEGER,
                ip_address TEXT,
                exit_reader INTEGER,
                reader_out_idle_s INTEGER,
                last_heartbeat DATETIME,
                last_activity DATETIME
            );

            -- Index untuk query yang sering dipakai
            CREATE INDEX IF NOT EXISTS idx_access_logs_timestamp
                ON access_logs(timestamp DESC);
            CREATE INDEX IF NOT EXISTS idx_access_logs_uid
                ON access_logs(uid);
            CREATE INDEX IF NOT EXISTS idx_cards_uid
                ON cards(uid);
            CREATE INDEX IF NOT EXISTS idx_schedules_access_level
                ON schedules(access_level);
            CREATE INDEX IF NOT EXISTS idx_sd_schedule
                ON schedule_doors(schedule_id);
            CREATE INDEX IF NOT EXISTS idx_sd_door
                ON schedule_doors(door_id);
            CREATE INDEX IF NOT EXISTS idx_dda_door
                ON division_door_access(door_id);
            CREATE UNIQUE INDEX IF NOT EXISTS idx_dda_door_division_ci
                ON division_door_access(door_id, LOWER(division));
            CREATE INDEX IF NOT EXISTS idx_cda_door
                ON card_door_access(door_id);
            CREATE INDEX IF NOT EXISTS idx_cda_card
                ON card_door_access(card_id);
                
            -- Akun user untuk login dashboard
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                username TEXT UNIQUE NOT NULL,
                hashed_password TEXT NOT NULL,
                full_name TEXT NOT NULL,
                role TEXT NOT NULL DEFAULT 'viewer',
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            );
        """)
        await db.commit()

        # Migrasi tabel cards: uid menjadi nullable + kolom division
        cursor = await db.execute("PRAGMA table_info(cards)")
        card_cols = {row[1]: row for row in await cursor.fetchall()}
        uid_col = card_cols.get("uid")
        has_division = "division" in card_cols

        if uid_col and uid_col[3] == 1:
            div_select = "division" if has_division else "NULL"
            await db.executescript(f"""
                CREATE TABLE cards_new (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    uid TEXT UNIQUE,
                    card_holder TEXT NOT NULL,
                    division TEXT,
                    access_level TEXT NOT NULL,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at DATETIME NOT NULL,
                    updated_at DATETIME NOT NULL
                );
                INSERT INTO cards_new (id, uid, card_holder, division, access_level, is_active, created_at, updated_at)
                SELECT id, uid, card_holder, {div_select}, access_level, is_active, created_at, updated_at FROM cards;
                DROP TABLE cards;
                ALTER TABLE cards_new RENAME TO cards;
                CREATE INDEX IF NOT EXISTS idx_cards_uid ON cards(uid);
                CREATE INDEX IF NOT EXISTS idx_cards_division ON cards(division);
            """)
            print("[Database] 🔄 Migrasi tabel cards selesai (uid nullable + division)")
        elif not has_division:
            await db.execute("ALTER TABLE cards ADD COLUMN division TEXT;")
            await db.execute("CREATE INDEX IF NOT EXISTS idx_cards_division ON cards(division);")
        else:
            await db.execute("CREATE INDEX IF NOT EXISTS idx_cards_division ON cards(division);")

        # Migrasi kolom tambahan di tabel access_logs jika belum ada
        try:
            await db.execute("ALTER TABLE access_logs ADD COLUMN division TEXT;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE access_logs ADD COLUMN door_id INTEGER;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE access_logs ADD COLUMN direction TEXT;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE access_logs ADD COLUMN received_at DATETIME;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE access_logs ADD COLUMN event_id TEXT;")
        except Exception:
            pass
        await db.execute("CREATE INDEX IF NOT EXISTS idx_access_logs_door_id ON access_logs(door_id);")
        await db.execute("CREATE INDEX IF NOT EXISTS idx_access_logs_dir_ts ON access_logs(direction, timestamp);")
        await db.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_access_logs_event_id ON access_logs(event_id) WHERE event_id IS NOT NULL;"
        )

        # Backfill log lama yang belum memiliki direction / received_at
        await db.execute(
            """UPDATE access_logs
               SET direction = 'out'
               WHERE direction IS NULL
                 AND (UPPER(uid) = 'BUTTON' OR LOWER(COALESCE(denied_reason, '')) = 'manual_unlock')"""
        )
        await db.execute(
            "UPDATE access_logs SET received_at = timestamp WHERE received_at IS NULL"
        )

        # Migrasi kolom door_scope di tabel schedules jika belum ada (default 'all' = Semua Pintu)
        try:
            await db.execute("ALTER TABLE schedules ADD COLUMN door_scope TEXT NOT NULL DEFAULT 'all';")
        except Exception:
            pass

        # Migrasi kolom tambahan di tabel doors jika belum ada
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN free_heap INTEGER;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN max_alloc_heap INTEGER;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN mac_address TEXT;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN access_mode TEXT NOT NULL DEFAULT 'default';")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN exit_reader INTEGER;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN reader_out_idle_s INTEGER;")
        except Exception:
            pass
        try:
            await db.execute("ALTER TABLE doors ADD COLUMN ip_address TEXT;")
        except Exception:
            pass
        await db.commit()

        # Seed Owner Account
        cursor = await db.execute("SELECT COUNT(*) FROM users")
        count = (await cursor.fetchone())[0]
        if count == 0:
            hashed = bcrypt.hashpw(DEFAULT_OWNER_PASS.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
            await db.execute(
                "INSERT INTO users (username, hashed_password, full_name, role, is_active, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (DEFAULT_OWNER_USER, hashed, "Super Administrator", "owner", 1, now_local(), now_local())
            )
            await db.commit()
            print(f"[Database] 👑 Akun Owner default dibuat: {DEFAULT_OWNER_USER}")

    print("[Database] ✅ Database siap:", DATABASE_PATH)

