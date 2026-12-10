from __future__ import annotations

import hashlib
import io
import time
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

from db_config import get_connection

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SCHEMA_PATH = PROJECT_ROOT / "sql" / "01_schema.sql"

NUM_STATIONS = 500
NUM_USERS = 50_000
NUM_TRIPS = 500_000
# Fast startværdi, så data bliver ens ved hver kørsel
SEED = 42

DISTRICTS = [
    ("Midtbyen", 10.2039, 56.1572),
    ("Frederiksbjerg", 10.1970, 56.1465),
    ("Trojborg", 10.2120, 56.1715),
    ("Aarhus O", 10.2230, 56.1635),
    ("Vesterbro", 10.1890, 56.1585),
    ("Marselisborg", 10.1950, 56.1330),
    ("Skejby", 10.1840, 56.1920),
    ("Viby J", 10.1610, 56.1260),
]

REGIONS = ["Midtjylland", "Hovedstaden", "Syddanmark", "Nordjylland", "Sjaelland"]
TIERS = ["free", "standard", "plus", "student"]
TIER_PROBS = [0.40, 0.30, 0.15, 0.15]


def generate_stations(rng: np.random.Generator) -> list[tuple[int, str, str]]:
    rows: list[tuple[int, str, str]] = []
    for sid in range(1, NUM_STATIONS + 1):
        district, _, _ = DISTRICTS[(sid - 1) % len(DISTRICTS)]
        name = f"Station {sid :03d} - {district }"
        rows.append((sid, name, district))
    return rows


def generate_users(rng: np.random.Generator) -> list[tuple[int, str, str, str, str]]:
    tiers = rng.choice(TIERS, size=NUM_USERS, p=TIER_PROBS)
    regions = rng.choice(REGIONS, size=NUM_USERS)
    day_offsets = rng.integers(0, 900, size=NUM_USERS)
    base_date = datetime(2023, 6, 1, 0, 0, 0)

    rows: list[tuple[int, str, str, str, str]] = []
    for uid in range(1, NUM_USERS + 1):
        email = f"user_{uid :06d}@aarhusbike.dk"
        created_at = (base_date + timedelta(days=int(day_offsets[uid - 1]))).strftime(
            "%Y-%m-%d %H:%M:%S"
        )
        rows.append(
            (uid, email, str(tiers[uid - 1]), str(regions[uid - 1]), created_at)
        )
    return rows


# Genererer 500.000 ture og sender dem til databasen med COPY
def stream_trips_copy(cur, rng: np.random.Generator) -> None:
    statuses = np.array(
        ["completed"] * 440_000
        + ["cancelled"] * 30_000
        + ["disputed"] * 20_000
        + ["active"] * 10_000
    )
    rng.shuffle(statuses)

    bike_types = np.array(
        ["classic"] * 250_000 + ["ebike"] * 190_000 + ["cargo"] * 60_000
    )
    rng.shuffle(bike_types)

    user_ids = rng.integers(1, NUM_USERS + 1, size=NUM_TRIPS)
    station_ids = rng.integers(1, NUM_STATIONS + 1, size=NUM_TRIPS)

    # Sikrer, at testbruger 12345 har ture nok til opslagene i eksperiment 3
    pinned_indices = np.arange(0, 15)
    user_ids[pinned_indices] = 12345
    statuses[0] = "active"
    statuses[1] = "active"
    statuses[2:15] = "completed"

    start_epoch = datetime(2024, 1, 1, 0, 0, 0)
    total_seconds = int((datetime(2026, 11, 1, 0, 0, 0) - start_epoch).total_seconds())
    # Starttider i tilfældig rækkefølge, så tabellen ikke ligger sorteret efter tid
    sec_offsets = rng.integers(0, total_seconds, size=NUM_TRIPS)
    sec_offsets[0] = int((datetime(2026, 6, 15, 9, 0, 0) - start_epoch).total_seconds())
    sec_offsets[1] = int(
        (datetime(2026, 9, 20, 14, 15, 0) - start_epoch).total_seconds()
    )

    durations = rng.integers(5, 125, size=NUM_TRIPS)
    # Prisen følger varigheden med lidt støj
    prices = np.round(
        np.clip(
            8.0 + durations * 1.15 + rng.normal(0.0, 4.0, size=NUM_TRIPS), 5.0, 250.0
        ),
        2,
    )

    columns = (
        "user_id, station_id, status, bike_type, tracking_code, "
        "started_at, duration_min, price_dkk, route_summary"
    )

    batch_size = 25_000
    with cur.copy(f"COPY trips ({columns }) FROM STDIN WITH (FORMAT csv)") as copy:
        for start in range(0, NUM_TRIPS, batch_size):
            end = min(start + batch_size, NUM_TRIPS)
            buf = io.StringIO()
            for i in range(start, end):
                uid = int(user_ids[i])
                sid = int(station_ids[i])
                st = str(statuses[i])
                bt = str(bike_types[i])
                code = (
                    "ABK-"
                    + hashlib.sha256(f"trip-{i }".encode("ascii")).hexdigest()[:36]
                )

                dt_start = start_epoch + timedelta(seconds=int(sec_offsets[i]))
                started_str = dt_start.strftime("%Y-%m-%d %H:%M:%S")
                dur = int(durations[i])
                price = f"{prices [i ]:.2f}"

                summary = (
                    f"AarhusBike tur #{i +1 :06d} fra station {sid :03d} med {bt :<7s} "
                    f"status={st :<9s} korridor=Midtbyen-Nord"
                )

                buf.write(
                    f"{uid },{sid },{st },{bt },{code },{started_str },{dur },{price },{summary }\n"
                )
            copy.write(buf.getvalue())


def setup_database() -> None:
    t0 = time.perf_counter()
    rng = np.random.default_rng(SEED)

    schema_sql = SCHEMA_PATH.read_text(encoding="utf-8")
    stations = generate_stations(rng)
    users = generate_users(rng)

    with get_connection(autocommit=False) as conn:
        with conn.cursor() as cur:
            print("Applying schema from sql/01_schema.sql...")
            cur.execute(schema_sql)

            print(f"Loading {NUM_STATIONS :,} stations...")
            with cur.copy(
                "COPY stations (station_id, station_name, district) FROM STDIN"
            ) as copy:
                for row in stations:
                    copy.write_row(row)

            print(f"Loading {NUM_USERS :,} users...")
            with cur.copy(
                "COPY users (user_id, email, membership_tier, region, created_at) FROM STDIN"
            ) as copy:
                for row in users:
                    copy.write_row(row)

            print(f"Loading {NUM_TRIPS :,} trips via COPY...")
            stream_trips_copy(cur, rng)
        conn.commit()

    with get_connection(autocommit=True) as conn:
        with conn.cursor() as cur:
            print("Running VACUUM ANALYZE...")
            # Opdatér statistik, så planlæggeren kender data
            cur.execute("VACUUM ANALYZE;")

            cur.execute("""
                SELECT
                    (SELECT COUNT(*) FROM stations),
                    (SELECT COUNT(*) FROM users),
                    (SELECT COUNT(*) FROM trips),
                    pg_size_pretty(pg_relation_size('trips')),
                    pg_size_pretty(pg_total_relation_size('trips')),
                    (SELECT round(correlation::numeric, 4)
                     FROM pg_stats
                     WHERE tablename = 'trips' AND attname = 'started_at')
                """)
            st_cnt, u_cnt, t_cnt, heap_sz, total_sz, corr = cur.fetchone()
            elapsed = time.perf_counter() - t0
            print(
                f"\nDatabase setup complete in {elapsed :.2f}s:\n"
                f"  stations: {st_cnt :,} | users: {u_cnt :,} | trips: {t_cnt :,}\n"
                f"  trips heap size: {heap_sz } | total size: {total_sz }\n"
                f"  initial started_at correlation: {corr }"
            )


if __name__ == "__main__":
    setup_database()
