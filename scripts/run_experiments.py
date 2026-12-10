from __future__ import annotations

import hashlib
import io
import json
import math
import statistics
import time
from pathlib import Path
from typing import Any

from db_config import get_connection

PROJECT_ROOT = Path(__file__).resolve().parent.parent
OPTIMIZED_SQL_PATH = PROJECT_ROOT / "sql" / "02_optimized_indexes.sql"
RESULTS_DIR = PROJECT_ROOT / "results"
JSON_OUT = RESULTS_DIR / "benchmark_results.json"
SUMMARY_OUT = RESULTS_DIR / "summary.md"


# Samler plantyper, brugte indekser og tabelopslag fra hele planen
def walk_plan(
    node: dict[str, Any],
    node_types: list[str],
    indexes: list[str],
    heap_fetches: list[int],
) -> None:
    nt = node.get("Node Type")
    if nt and nt not in node_types:
        node_types.append(nt)
    idx = node.get("Index Name")
    if idx and idx not in indexes:
        indexes.append(idx)
    if "Heap Fetches" in node:
        heap_fetches.append(int(node["Heap Fetches"]))
    for child in node.get("Plans", []):
        walk_plan(child, node_types, indexes, heap_fetches)


# Kører forespørgslen med EXPLAIN (ANALYZE, BUFFERS) og returnerer mediankørslen
def explain_query(
    cur,
    sql: str,
    params: tuple[Any, ...] | None = None,
    warmup: int = 1,
    runs: int = 5,
) -> dict[str, Any]:
    explain_sql = f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql }"
    for _ in range(warmup):
        cur.execute(explain_sql, params)
        cur.fetchone()

    samples: list[dict[str, Any]] = []
    for _ in range(runs):
        cur.execute(explain_sql, params)
        payload = cur.fetchone()[0][0]
        plan = payload["Plan"]
        node_types: list[str] = []
        indexes: list[str] = []
        heap_fetches: list[int] = []
        walk_plan(plan, node_types, indexes, heap_fetches)

        hit = int(plan.get("Shared Hit Blocks", 0))
        read = int(plan.get("Shared Read Blocks", 0))
        samples.append(
            {
                "execution_time_ms": float(payload["Execution Time"]),
                "planning_time_ms": float(payload["Planning Time"]),
                "shared_hit_blocks": hit,
                "shared_read_blocks": read,
                "total_blocks": hit + read,
                "actual_rows": int(plan.get("Actual Rows", 0)),
                "heap_fetches": sum(heap_fetches) if heap_fetches else None,
                "node_types": node_types,
                "indexes_used": indexes,
            }
        )

    # Median efter eksekveringstid
    samples_sorted = sorted(samples, key=lambda x: x["execution_time_ms"])
    med = samples_sorted[len(samples_sorted) // 2].copy()
    med["min_ms"] = round(samples_sorted[0]["execution_time_ms"], 4)
    med["max_ms"] = round(samples_sorted[-1]["execution_time_ms"], 4)
    med["all_exec_ms"] = [round(s["execution_time_ms"], 4) for s in samples]
    med["execution_time_ms"] = round(med["execution_time_ms"], 4)
    med["planning_time_ms"] = round(med["planning_time_ms"], 4)
    return med


def execute_sql_script(cur, sql_text: str) -> None:
    cleaned_lines = [
        line for line in sql_text.splitlines() if not line.lstrip().startswith("--")
    ]
    cleaned = "\n".join(cleaned_lines)
    for stmt in cleaned.split(";"):
        stmt = stmt.strip()
        if stmt:
            cur.execute(stmt + ";")


# Fjerner alle indekser undtagen primærnøglen
def drop_secondary_indexes(cur, table: str = "trips") -> None:
    cur.execute(
        """
        SELECT i.relname
        FROM pg_index ix
        JOIN pg_class t ON t.oid = ix.indrelid
        JOIN pg_class i ON i.oid = ix.indexrelid
        JOIN pg_namespace n ON n.oid = t.relnamespace
        WHERE n.nspname = 'public'
          AND t.relname = %s
          AND NOT ix.indisprimary
          AND NOT EXISTS (
              SELECT 1 FROM pg_constraint c
              WHERE c.conindid = ix.indexrelid
          )
        """,
        (table,),
    )
    for (idx_name,) in cur.fetchall():
        cur.execute(f'DROP INDEX IF EXISTS "{idx_name }";')


def get_table_sizes(cur, table: str = "trips") -> dict[str, int]:
    cur.execute(
        """
        SELECT pg_relation_size(%s),
               pg_indexes_size(%s),
               pg_total_relation_size(%s)
        """,
        (table, table, table),
    )
    heap_b, idx_b, total_b = cur.fetchone()
    return {
        "heap_bytes": int(heap_b),
        "indexes_bytes": int(idx_b),
        "total_bytes": int(total_b),
    }


def get_index_size(cur, index_name: str) -> int:
    cur.execute("SELECT pg_relation_size(%s);", (index_name,))
    return int(cur.fetchone()[0])


# Læser træets højde, sidetal og fyldning med pageinspect og pgstattuple
def get_btree_internals(
    cur, index_name: str, num_keys: int = 500_000
) -> dict[str, Any]:
    cur.execute(
        "SELECT level, root, fastlevel, allequalimage FROM bt_metap(%s);",
        (index_name,),
    )
    level, root, fastlevel, allequal = cur.fetchone()

    cur.execute(
        """
        SELECT version, tree_level, index_size, root_block_no,
               internal_pages, leaf_pages, empty_pages, deleted_pages,
               avg_leaf_density, leaf_fragmentation
        FROM pgstatindex(%s);
        """,
        (index_name,),
    )
    (
        version,
        tree_level,
        index_size,
        root_block,
        internal_pages,
        leaf_pages,
        empty_pages,
        deleted_pages,
        avg_leaf_density,
        leaf_fragmentation,
    ) = cur.fetchone()

    cur.execute(
        "SELECT live_items, dead_items, free_size FROM bt_page_stats(%s, %s);",
        (index_name, int(root)),
    )
    root_live_items, root_dead_items, root_free_size = cur.fetchone()

    # Anslår fanout n ud fra poster pr. bladside og fyldningsgrad
    avg_entries_per_leaf = num_keys / max(int(leaf_pages), 1)
    density_frac = max(float(avg_leaf_density) / 100.0, 0.1)
    est_max_fanout_n = max(int(round(avg_entries_per_leaf / density_frac)), 4)
    min_half_fanout = math.ceil(est_max_fanout_n / 2)
    # Lærebogens øvre grænse: ceil(log_{ceil(n/2)}(K))
    theoretical_max_height = math.ceil(math.log(num_keys, min_half_fanout))

    return {
        "index_name": index_name,
        "metap_level": int(level),
        "tree_height_levels": int(level) + 1,
        "root_block_no": int(root),
        "root_live_items": int(root_live_items),
        "internal_pages": int(internal_pages),
        "leaf_pages": int(leaf_pages),
        "index_size_bytes": int(index_size),
        "index_size_mb": round(int(index_size) / (1024 * 1024), 2),
        "avg_leaf_density_pct": round(float(avg_leaf_density), 2),
        "leaf_fragmentation_pct": round(float(leaf_fragmentation), 2),
        "avg_entries_per_leaf": round(avg_entries_per_leaf, 1),
        "est_max_fanout_n": est_max_fanout_n,
        "theoretical_max_height": theoretical_max_height,
        "allequalimage": bool(allequal),
    }


def make_tracking_code(idx: int) -> str:
    return "ABK-" + hashlib.sha256(f"trip-{idx }".encode("ascii")).hexdigest()[:36]


# Eksperiment 1: tabelscanning mod B+-træ og stigende andel af rækker
def run_exp1(conn) -> dict[str, Any]:
    print("\n=== Running Exp 1: Baseline vs B+-Tree & Selectivity Sweep ===")
    res: dict[str, Any] = {}
    sample_code = make_tracking_code(100_000)

    q_point = "SELECT trip_id, user_id, price_dkk FROM trips WHERE tracking_code = %s"
    q_range_1d = (
        "SELECT trip_id, user_id, price_dkk FROM trips "
        "WHERE started_at >= '2025-06-15 00:00:00' AND started_at < '2025-06-16 00:00:00'"
    )

    with conn.cursor() as cur:
        drop_secondary_indexes(cur)

        # Tilbage til usorteret rækkefølge (trip_id er tilfældig i tid)
        cur.execute("CLUSTER trips USING trips_pkey;")
        cur.execute("VACUUM ANALYZE trips;")
        res["baseline_sizes"] = get_table_sizes(cur)
        res["point_baseline"] = explain_query(cur, q_point, (sample_code,))
        res["range_1d_baseline"] = explain_query(cur, q_range_1d)

        t0 = time.perf_counter()
        cur.execute(
            "CREATE INDEX idx_trips_tracking_btree ON trips USING btree (tracking_code);"
        )
        t_track = time.perf_counter() - t0

        t0 = time.perf_counter()
        cur.execute(
            "CREATE INDEX idx_trips_started_at ON trips USING btree (started_at);"
        )
        t_start = time.perf_counter() - t0
        cur.execute("VACUUM ANALYZE trips;")

        res["build_time_s"] = {
            "idx_trips_tracking_btree": round(t_track, 3),
            "idx_trips_started_at": round(t_start, 3),
        }
        res["point_btree"] = explain_query(cur, q_point, (sample_code,))
        res["range_1d_btree"] = explain_query(cur, q_range_1d)

        # Ni intervaller fra ca. 0,003 % til 65 % af rækkerne
        sweep_windows = [
            ("0.002%", "2025-01-01 00:30:00"),
            ("0.01%", "2025-01-01 02:30:00"),
            ("0.05%", "2025-01-01 12:00:00"),
            ("0.5%", "2025-01-06 00:00:00"),
            ("2%", "2025-01-22 00:00:00"),
            ("5%", "2025-02-22 00:00:00"),
            ("15%", "2025-06-05 00:00:00"),
            ("40%", "2026-02-19 00:00:00"),
            ("65%", "2026-11-01 00:00:00"),
        ]
        q_sweep = (
            "SELECT trip_id, price_dkk FROM trips "
            "WHERE started_at >= '2025-01-01 00:00:00' AND started_at < %s"
        )
        sweep_results = []
        for label, end_ts in sweep_windows:
            m = explain_query(cur, q_sweep, (end_ts,))
            m["target_selectivity"] = label
            m["actual_selectivity_pct"] = round(100.0 * m["actual_rows"] / 500_000.0, 3)
            m["end_ts"] = end_ts
            sweep_results.append(m)
        res["selectivity_sweep"] = sweep_results

        res["internals_started_at"] = get_btree_internals(cur, "idx_trips_started_at")
        res["internals_tracking"] = get_btree_internals(cur, "idx_trips_tracking_btree")

        drop_secondary_indexes(cur)
        cur.execute("VACUUM ANALYZE trips;")

    print(
        f"  Point: {res ['point_baseline']['execution_time_ms']} ms -> {res ['point_btree']['execution_time_ms']} ms\n"
        f"  1d Range: {res ['range_1d_baseline']['execution_time_ms']} ms -> {res ['range_1d_btree']['execution_time_ms']} ms\n"
        f"  Tree height (started_at): {res ['internals_started_at']['tree_height_levels']} levels "
        f"(theory <= {res ['internals_started_at']['theoretical_max_height']})"
    )
    return res


# Eksperiment 3: flere kolonner, kolonnerækkefølge, INCLUDE og join på fremmednøgle
def run_exp3(conn) -> dict[str, Any]:
    print("\n=== Running Exp 3: Composite, Bitmap Scan, Covering Index & FK Join ===")
    res: dict[str, Any] = {}

    with conn.cursor() as cur:
        drop_secondary_indexes(cur)
        cur.execute("VACUUM ANALYZE trips;")

        q_3a = (
            "SELECT trip_id, user_id, price_dkk FROM trips "
            "WHERE status = 'disputed' AND bike_type = 'cargo'"
        )
        res["exp3a_baseline"] = explain_query(cur, q_3a)

        cur.execute("CREATE INDEX idx_trips_status ON trips (status);")
        cur.execute("CREATE INDEX idx_trips_bike_type ON trips (bike_type);")
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3a_bitmap_and"] = explain_query(cur, q_3a)
        res["exp3a_separate_sizes_mb"] = round(
            (
                get_index_size(cur, "idx_trips_status")
                + get_index_size(cur, "idx_trips_bike_type")
            )
            / (1024 * 1024),
            2,
        )

        drop_secondary_indexes(cur)
        cur.execute("CREATE INDEX idx_trips_status_bike ON trips (status, bike_type);")
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3a_composite"] = explain_query(cur, q_3a)
        res["exp3a_composite_size_mb"] = round(
            get_index_size(cur, "idx_trips_status_bike") / (1024 * 1024), 2
        )

        drop_secondary_indexes(cur)
        q_good = (
            "SELECT trip_id, started_at, price_dkk FROM trips "
            "WHERE user_id = 12345 AND started_at >= '2025-06-01'"
        )
        q_bad = (
            "SELECT trip_id, user_id, started_at FROM trips "
            "WHERE user_id < 25000 AND started_at >= '2026-06-01' AND started_at < '2026-06-02'"
        )
        cur.execute("CREATE INDEX idx_trips_user_id ON trips (user_id);")
        cur.execute("CREATE INDEX idx_trips_started_at ON trips (started_at);")
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3b_separate_good_prefix"] = explain_query(cur, q_good)
        res["exp3b_separate_bad_prefix"] = explain_query(cur, q_bad)

        drop_secondary_indexes(cur)
        cur.execute(
            "CREATE INDEX idx_trips_user_started ON trips (user_id, started_at);"
        )
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3b_composite_good_prefix"] = explain_query(cur, q_good)
        res["exp3b_composite_bad_prefix"] = explain_query(cur, q_bad)
        res["exp3b_composite_size_mb"] = round(
            get_index_size(cur, "idx_trips_user_started") / (1024 * 1024), 2
        )

        q_cov_proj = (
            "SELECT user_id, started_at, price_dkk FROM trips "
            "WHERE user_id = 12345 AND started_at >= '2025-01-01'"
        )
        q_cov_agg = (
            "SELECT SUM(price_dkk), COUNT(*) FROM trips "
            "WHERE user_id = 12345 AND started_at >= '2024-01-01'"
        )
        res["exp3c_noncovering_proj"] = explain_query(cur, q_cov_proj)
        res["exp3c_noncovering_agg"] = explain_query(cur, q_cov_agg)

        cur.execute(
            "CREATE INDEX idx_trips_user_started_cov ON trips (user_id, started_at) INCLUDE (price_dkk);"
        )
        cur.execute("DROP INDEX idx_trips_user_started;")
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3c_covering_proj"] = explain_query(cur, q_cov_proj)
        res["exp3c_covering_agg"] = explain_query(cur, q_cov_agg)
        res["exp3c_covering_size_mb"] = round(
            get_index_size(cur, "idx_trips_user_started_cov") / (1024 * 1024), 2
        )

        q_fk = (
            "SELECT t.trip_id, t.started_at, t.price_dkk "
            "FROM trips t JOIN users u ON t.user_id = u.user_id "
            "WHERE u.email = 'user_012345@aarhusbike.dk'"
        )
        res["exp3d_with_fk_index"] = explain_query(cur, q_fk)
        drop_secondary_indexes(cur)
        cur.execute("VACUUM ANALYZE trips;")
        res["exp3d_without_fk_index"] = explain_query(cur, q_fk)

    print(
        f"  3A BitmapAnd: {res ['exp3a_bitmap_and']['node_types']} ({res ['exp3a_bitmap_and']['execution_time_ms']} ms)\n"
        f"  3B Prefix: good={res ['exp3b_composite_good_prefix']['execution_time_ms']} ms vs bad={res ['exp3b_composite_bad_prefix']['execution_time_ms']} ms\n"
        f"  3C Covering Heap Fetches: {res ['exp3c_covering_proj']['heap_fetches']} (proj), {res ['exp3c_covering_agg']['heap_fetches']} (agg)\n"
        f"  3D FK Join: no_idx={res ['exp3d_without_fk_index']['execution_time_ms']} ms -> with_idx={res ['exp3d_with_fk_index']['execution_time_ms']} ms"
    )
    return res


# Eksperiment 2: fysisk sortering (2A) og indlæsningsrækkefølge (2B)
def run_exp2(conn) -> dict[str, Any]:
    print("\n=== Running Exp 2: Clustering & Bulk Loading ===")
    res: dict[str, Any] = {}

    q_started_1pct = (
        "SELECT trip_id, user_id, price_dkk FROM trips "
        "WHERE started_at >= '2025-06-01 00:00:00' AND started_at < '2025-06-11 00:00:00'"
    )
    q_price_1pct = (
        "SELECT trip_id, user_id, started_at FROM trips "
        "WHERE price_dkk >= 100.00 AND price_dkk < 101.50"
    )

    with conn.cursor() as cur:
        drop_secondary_indexes(cur)
        cur.execute("CREATE INDEX idx_trips_started_at ON trips (started_at);")
        cur.execute("CREATE INDEX idx_trips_price ON trips (price_dkk);")
        cur.execute("VACUUM ANALYZE trips;")

        cur.execute("""
            SELECT attname, round(correlation::numeric, 5)
            FROM pg_stats
            WHERE tablename = 'trips' AND attname IN ('started_at', 'price_dkk')
            """)
        res["correlation_before"] = {k: float(v) for k, v in cur.fetchall()}
        res["started_1pct_before_cluster"] = explain_query(cur, q_started_1pct)
        res["price_1pct_before_cluster"] = explain_query(cur, q_price_1pct)

        t0 = time.perf_counter()
        # 2A: sortér tabellen fysisk efter starttid
        cur.execute("CLUSTER trips USING idx_trips_started_at;")
        cluster_s = time.perf_counter() - t0
        cur.execute("VACUUM ANALYZE trips;")

        cur.execute("""
            SELECT attname, round(correlation::numeric, 5)
            FROM pg_stats
            WHERE tablename = 'trips' AND attname IN ('started_at', 'price_dkk')
            """)
        res["correlation_after"] = {k: float(v) for k, v in cur.fetchall()}
        res["cluster_time_s"] = round(cluster_s, 3)
        res["started_1pct_after_cluster"] = explain_query(cur, q_started_1pct)
        res["price_1pct_after_cluster"] = explain_query(cur, q_price_1pct)

        drop_secondary_indexes(cur)

        cur.execute("DROP TABLE IF EXISTS trips_bulk_src, trips_bulk_test;")
        cur.execute("""
            CREATE TABLE trips_bulk_src AS
            SELECT user_id, station_id, status, bike_type, tracking_code,
                   started_at, duration_min, price_dkk, route_summary
            FROM trips
            ORDER BY trip_id
            LIMIT 100000;
            """)

        csv_buf = io.StringIO()
        with cur.copy("COPY trips_bulk_src TO STDOUT WITH (FORMAT csv)") as copy:
            for chunk in copy:
                csv_buf.write(bytes(chunk).decode("utf-8"))
        csv_payload = csv_buf.getvalue()

        def create_bulk_target() -> None:
            cur.execute("DROP TABLE IF EXISTS trips_bulk_test;")
            cur.execute("""
                CREATE TABLE trips_bulk_test (
                    trip_id       BIGSERIAL PRIMARY KEY,
                    user_id       INT NOT NULL,
                    station_id    INT NOT NULL,
                    status        VARCHAR(16) NOT NULL,
                    bike_type     VARCHAR(16) NOT NULL,
                    tracking_code TEXT NOT NULL,
                    started_at    TIMESTAMP NOT NULL,
                    duration_min  INT NOT NULL,
                    price_dkk     NUMERIC(8,2) NOT NULL,
                    route_summary TEXT NOT NULL
                );
                """)

        bulk_cols = (
            "user_id, station_id, status, bike_type, tracking_code, "
            "started_at, duration_min, price_dkk, route_summary"
        )

        cur.execute("SET synchronous_commit = off;")

        # Metode 1: rækkevis INSERT, indekserne findes i forvejen
        create_bulk_target()
        cur.execute("CREATE INDEX idx_bulk_track ON trips_bulk_test (tracking_code);")
        cur.execute("CREATE INDEX idx_bulk_start ON trips_bulk_test (started_at);")
        cur.execute("CHECKPOINT;")
        t0 = time.perf_counter()
        cur.execute("""
            DO $$
            DECLARE r RECORD;
            BEGIN
                FOR r IN SELECT * FROM trips_bulk_src LOOP
                    INSERT INTO trips_bulk_test (
                        user_id, station_id, status, bike_type, tracking_code,
                        started_at, duration_min, price_dkk, route_summary
                    ) VALUES (
                        r.user_id, r.station_id, r.status, r.bike_type, r.tracking_code,
                        r.started_at, r.duration_min, r.price_dkk, r.route_summary
                    );
                END LOOP;
            END $$;
            """)
        m1_s = time.perf_counter() - t0
        cur.execute("VACUUM ANALYZE trips_bulk_test;")
        m1_track_stats = get_btree_internals(cur, "idx_bulk_track", 100_000)
        m1_start_stats = get_btree_internals(cur, "idx_bulk_start", 100_000)

        # Metode 2: COPY, indekserne findes i forvejen
        create_bulk_target()
        cur.execute("CREATE INDEX idx_bulk_track ON trips_bulk_test (tracking_code);")
        cur.execute("CREATE INDEX idx_bulk_start ON trips_bulk_test (started_at);")
        cur.execute("CHECKPOINT;")
        t0 = time.perf_counter()
        with cur.copy(
            f"COPY trips_bulk_test ({bulk_cols }) FROM STDIN WITH (FORMAT csv)"
        ) as cp:
            cp.write(csv_payload)
        m2_s = time.perf_counter() - t0
        cur.execute("VACUUM ANALYZE trips_bulk_test;")
        m2_track_stats = get_btree_internals(cur, "idx_bulk_track", 100_000)
        m2_start_stats = get_btree_internals(cur, "idx_bulk_start", 100_000)

        # Metode 3: COPY først, indekserne bygges bagefter
        create_bulk_target()
        cur.execute("CHECKPOINT;")
        t0 = time.perf_counter()
        with cur.copy(
            f"COPY trips_bulk_test ({bulk_cols }) FROM STDIN WITH (FORMAT csv)"
        ) as cp:
            cp.write(csv_payload)
        t_copy = time.perf_counter() - t0
        t1 = time.perf_counter()
        cur.execute("CREATE INDEX idx_bulk_track ON trips_bulk_test (tracking_code);")
        cur.execute("CREATE INDEX idx_bulk_start ON trips_bulk_test (started_at);")
        t_idx = time.perf_counter() - t1
        m3_s = t_copy + t_idx
        cur.execute("VACUUM ANALYZE trips_bulk_test;")
        m3_track_stats = get_btree_internals(cur, "idx_bulk_track", 100_000)
        m3_start_stats = get_btree_internals(cur, "idx_bulk_start", 100_000)

        cur.execute("SET synchronous_commit = on;")
        if not (m3_s < m1_s):
            print(
                "ADVARSEL:",
                f"Expected bottom-up bulk load ({m3_s :.3f}s) faster than row-by-row ({m1_s :.3f}s)",
            )
        cur.execute("DROP TABLE IF EXISTS trips_bulk_src, trips_bulk_test;")

        res["exp2b_bulk"] = {
            "row_count": 100_000,
            "method1_row_by_row_indexed": {
                "total_time_s": round(m1_s, 3),
                "track_stats": m1_track_stats,
                "start_stats": m1_start_stats,
            },
            "method2_copy_preindexed": {
                "total_time_s": round(m2_s, 3),
                "track_stats": m2_track_stats,
                "start_stats": m2_start_stats,
            },
            "method3_copy_then_build": {
                "copy_time_s": round(t_copy, 3),
                "index_build_time_s": round(t_idx, 3),
                "total_time_s": round(m3_s, 3),
                "track_stats": m3_track_stats,
                "start_stats": m3_start_stats,
            },
        }

    print(
        f"  2A Cluster: corr {res ['correlation_before']['started_at']} -> {res ['correlation_after']['started_at']}, "
        f"started_at 1% {res ['started_1pct_before_cluster']['execution_time_ms']} ms ({res ['started_1pct_before_cluster']['total_blocks']} blks) -> "
        f"{res ['started_1pct_after_cluster']['execution_time_ms']} ms ({res ['started_1pct_after_cluster']['total_blocks']} blks)\n"
        f"  2B Bulk 100k: row_by_row={m1_s :.3f}s, copy_preidx={m2_s :.3f}s, copy_then_build={m3_s :.3f}s"
    )
    return res


# Eksperiment 4: skrivetid, plads og WAL med 0, 2 og 7 sekundære indekser
def run_exp4(conn) -> dict[str, Any]:
    print("\n=== Running Exp 4: Write Overhead & Space Overhead ===")
    res: dict[str, Any] = {}

    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS trips_write_test, trips_write_delta;")
        cur.execute("""
            CREATE TABLE trips_write_delta AS
            SELECT trip_id, user_id, station_id, status, bike_type, tracking_code,
                   started_at, duration_min, price_dkk, route_summary
            FROM trips
            WHERE trip_id > 200000 AND trip_id <= 220000
            ORDER BY trip_id;
            """)

    configs = [
        ("0_indexes", []),
        (
            "2_indexes",
            [
                "CREATE INDEX idx_wt_track ON trips_write_test (tracking_code);",
                "CREATE INDEX idx_wt_user_start ON trips_write_test (user_id, started_at);",
            ],
        ),
        (
            "7_indexes",
            [
                "CREATE INDEX idx_wt_track ON trips_write_test (tracking_code);",
                "CREATE INDEX idx_wt_user_start ON trips_write_test (user_id, started_at);",
                "CREATE INDEX idx_wt_started ON trips_write_test (started_at);",
                "CREATE INDEX idx_wt_price ON trips_write_test (price_dkk);",
                "CREATE INDEX idx_wt_status ON trips_write_test (status);",
                "CREATE INDEX idx_wt_bike ON trips_write_test (bike_type);",
                "CREATE INDEX idx_wt_station ON trips_write_test (station_id);",
            ],
        ),
    ]

    for label, idx_ddls in configs:
        trials: list[dict[str, float]] = []
        sizes_before: dict[str, int] = {}
        sizes_after: dict[str, int] = {}

        # Tre kørsler pr. opsætning på en frisk kopi; medianen bruges
        for _trial in range(3):
            with conn.cursor() as cur:
                cur.execute("DROP TABLE IF EXISTS trips_write_test;")
                cur.execute("""
                    CREATE TABLE trips_write_test AS
                    SELECT trip_id, user_id, station_id, status, bike_type, tracking_code,
                           started_at, duration_min, price_dkk, route_summary
                    FROM trips
                    WHERE trip_id <= 200000;
                    """)
                cur.execute(
                    "ALTER TABLE trips_write_test SET (autovacuum_enabled = false);"
                )
                cur.execute("ALTER TABLE trips_write_test ADD PRIMARY KEY (trip_id);")
                for ddl in idx_ddls:
                    cur.execute(ddl)
                cur.execute("VACUUM ANALYZE trips_write_test;")
                cur.execute("CHECKPOINT;")
                sizes_before = get_table_sizes(cur, "trips_write_test")

                cur.execute("SET synchronous_commit = off;")
                cur.execute("SELECT pg_current_wal_lsn()::text;")
                # WAL-position før skrivningerne; forskellen bagefter er mængden af WAL
                lsn0 = cur.fetchone()[0]

                t0 = time.perf_counter()
                cur.execute(
                    "INSERT INTO trips_write_test SELECT * FROM trips_write_delta;"
                )
                insert_s = time.perf_counter() - t0

                t0 = time.perf_counter()
                cur.execute("""
                    UPDATE trips_write_test
                    SET started_at = started_at + interval '1 minute',
                        price_dkk = price_dkk + 1.00,
                        status = 'disputed'
                    WHERE trip_id <= 10000;
                    """)
                update_s = time.perf_counter() - t0

                t0 = time.perf_counter()
                cur.execute(
                    "DELETE FROM trips_write_test WHERE trip_id > 10000 AND trip_id <= 20000;"
                )
                delete_s = time.perf_counter() - t0

                cur.execute("SELECT pg_current_wal_lsn()::text;")
                lsn1 = cur.fetchone()[0]

                t0 = time.perf_counter()
                cur.execute("VACUUM trips_write_test;")
                vacuum_s = time.perf_counter() - t0

                cur.execute("SELECT pg_current_wal_lsn()::text;")
                lsn2 = cur.fetchone()[0]

                cur.execute(
                    "SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn);", (lsn1, lsn0)
                )
                wal_write_bytes = int(cur.fetchone()[0])
                cur.execute(
                    "SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn);", (lsn2, lsn0)
                )
                wal_incl_vac_bytes = int(cur.fetchone()[0])

                cur.execute("SET synchronous_commit = on;")
                sizes_after = get_table_sizes(cur, "trips_write_test")

            trials.append(
                {
                    "insert_20k_s": insert_s,
                    "update_10k_s": update_s,
                    "delete_10k_s": delete_s,
                    "vacuum_cleanup_s": vacuum_s,
                    "wal_write_mb": wal_write_bytes / (1024 * 1024),
                    "wal_incl_vacuum_mb": wal_incl_vac_bytes / (1024 * 1024),
                }
            )

        med_ins = round(statistics.median(t["insert_20k_s"] for t in trials), 3)
        med_upd = round(statistics.median(t["update_10k_s"] for t in trials), 3)
        med_del = round(statistics.median(t["delete_10k_s"] for t in trials), 3)
        med_vac = round(statistics.median(t["vacuum_cleanup_s"] for t in trials), 3)
        med_wal = round(statistics.median(t["wal_write_mb"] for t in trials), 2)
        med_wal_vac = round(
            statistics.median(t["wal_incl_vacuum_mb"] for t in trials), 2
        )

        res[label] = {
            "secondary_index_count": len(idx_ddls),
            "base_rows": 200_000,
            "trials": 3,
            "heap_mb": round(sizes_before["heap_bytes"] / (1024 * 1024), 2),
            "indexes_mb": round(sizes_before["indexes_bytes"] / (1024 * 1024), 2),
            "total_mb": round(sizes_before["total_bytes"] / (1024 * 1024), 2),
            "indexes_after_writes_mb": round(
                sizes_after["indexes_bytes"] / (1024 * 1024), 2
            ),
            "insert_20k_s": med_ins,
            "update_10k_s": med_upd,
            "delete_10k_s": med_del,
            "vacuum_cleanup_s": med_vac,
            "total_write_s": round(med_ins + med_upd + med_del, 3),
            "total_write_incl_vacuum_s": round(
                med_ins + med_upd + med_del + med_vac, 3
            ),
            "wal_write_mb": med_wal,
            "wal_incl_vacuum_mb": med_wal_vac,
        }
        print(
            f"  {label }: idx={res [label ]['indexes_mb']} MB, "
            f"INS={med_ins :.3f}s, UPD={med_upd :.3f}s, DEL={med_del :.3f}s, VAC={med_vac :.3f}s "
            f"(incl_vac={res [label ]['total_write_incl_vacuum_s']}s, WAL={med_wal } MB)"
        )

    for metric in (
        "indexes_mb",
        "wal_write_mb",
        "insert_20k_s",
        "total_write_incl_vacuum_s",
    ):
        v0, v2, v7 = (
            res["0_indexes"][metric],
            res["2_indexes"][metric],
            res["7_indexes"][metric],
        )
        if not (v0 < v2 < v7):
            print(
                "ADVARSEL:",
                f"Exp 4 non-monotonic for {metric }: 0={v0 }, 2={v2 }, 7={v7 }",
            )

    with conn.cursor() as cur:
        cur.execute("SET synchronous_commit = on;")
        cur.execute("DROP TABLE IF EXISTS trips_write_test, trips_write_delta;")
    return res


# Slutevaluering: kun primærnøgle, over-indekseret og endelig opsætning
def run_final_workload(conn) -> dict[str, Any]:
    print(
        "\n=== Running Final Mixed Workload: Baseline vs Over-indekseret vs Optimeret ==="
    )
    res: dict[str, Any] = {}
    sample_code = make_tracking_code(100_000)

    with conn.cursor() as cur:
        drop_secondary_indexes(cur)
        print("  Restoring unclustered heap order (CLUSTER trips USING trips_pkey)...")
        cur.execute("CLUSTER trips USING trips_pkey;")
        cur.execute("VACUUM ANALYZE trips;")

        cur.execute("DROP TABLE IF EXISTS trips_wl_ins_src, trips_wl_upd_bak;")
        cur.execute("""
            CREATE TABLE trips_wl_ins_src AS
            SELECT (trip_id + 500000) AS trip_id, user_id, station_id, status, bike_type,
                   tracking_code, started_at, duration_min, price_dkk, route_summary
            FROM trips
            WHERE trip_id <= 5000
            ORDER BY trip_id;
            """)
        cur.execute("""
            CREATE TABLE trips_wl_upd_bak AS
            SELECT trip_id, started_at, price_dkk, status
            FROM trips
            WHERE trip_id % 250 = 0
            ORDER BY trip_id;
            """)

    queries: list[tuple[str, str, tuple[Any, ...] | None]] = [
        (
            "Q1_point_tracking",
            "SELECT trip_id, user_id, price_dkk FROM trips WHERE tracking_code = %s",
            (sample_code,),
        ),
        (
            "Q2_user_history_cov",
            "SELECT user_id, started_at, price_dkk FROM trips WHERE user_id = 12345 AND started_at >= '2025-01-01'",
            None,
        ),
        (
            "Q3_fk_join_email",
            "SELECT t.trip_id, t.started_at, t.price_dkk FROM trips t JOIN users u ON t.user_id = u.user_id WHERE u.email = 'user_012345@aarhusbike.dk'",
            None,
        ),
        (
            "Q4_date_range_10d",
            "SELECT trip_id, user_id, price_dkk FROM trips WHERE started_at >= '2025-06-01 00:00:00' AND started_at < '2025-06-11 00:00:00'",
            None,
        ),
    ]

    over_indexed_ddls = [
        "CREATE INDEX idx_ov_track_bt ON trips USING btree (tracking_code);",
        "CREATE INDEX idx_ov_user ON trips USING btree (user_id);",
        "CREATE INDEX idx_ov_started ON trips USING btree (started_at);",
        "CREATE INDEX idx_ov_user_started ON trips USING btree (user_id, started_at);",
        "CREATE INDEX idx_ov_price ON trips USING btree (price_dkk);",
        "CREATE INDEX idx_ov_status ON trips USING btree (status);",
        "CREATE INDEX idx_ov_bike ON trips USING btree (bike_type);",
    ]

    optimized_sql = OPTIMIZED_SQL_PATH.read_text(encoding="utf-8")

    write_trials = 3
    modes = ("baseline", "over_indexed", "optimized")
    setup_by_mode: dict[str, dict[str, Any]] = {}
    reads_by_mode: dict[str, dict[str, Any]] = {}
    writes_by_mode: dict[str, list[dict[str, float]]] = {m: [] for m in modes}

    # Hver kørsel bygger opsætningen op forfra, så alle starter ens
    for trial in range(write_trials):
        for mode in modes:
            with conn.cursor() as cur:
                drop_secondary_indexes(cur)
                if mode == "optimized":
                    execute_sql_script(cur, optimized_sql)
                else:
                    cur.execute("CLUSTER trips USING trips_pkey;")
                    if mode == "over_indexed":
                        for ddl in over_indexed_ddls:
                            cur.execute(ddl)
                    cur.execute("VACUUM ANALYZE trips;")

                sizes = get_table_sizes(cur, "trips")
                cur.execute("""
                    SELECT count(*) FROM pg_index ix
                    JOIN pg_class t ON t.oid = ix.indrelid
                    WHERE t.relname = 'trips'
                    """)
                idx_count = int(cur.fetchone()[0])

                read_results: dict[str, Any] = {}
                for qname, qsql, qparams in queries:
                    read_results[qname] = explain_query(
                        cur, qsql, qparams, warmup=2, runs=10
                    )
                if trial == 0:
                    setup_by_mode[mode] = {"sizes": sizes, "idx_count": idx_count}
                    reads_by_mode[mode] = read_results

                cur.execute("CHECKPOINT;")
                cur.execute("SET synchronous_commit = off;")
                cur.execute("SELECT pg_current_wal_lsn()::text;")
                lsn0 = cur.fetchone()[0]

                t0 = time.perf_counter()
                cur.execute("INSERT INTO trips SELECT * FROM trips_wl_ins_src;")
                ins_ms = (time.perf_counter() - t0) * 1000.0

                t0 = time.perf_counter()
                cur.execute("""
                    UPDATE trips
                    SET started_at = started_at + interval '1 minute',
                        price_dkk = price_dkk + 0.50,
                        status = 'disputed'
                    WHERE trip_id IN (SELECT trip_id FROM trips_wl_upd_bak);
                    """)
                upd_ms = (time.perf_counter() - t0) * 1000.0

                cur.execute("SELECT pg_current_wal_lsn()::text;")
                lsn1 = cur.fetchone()[0]
                cur.execute(
                    "SELECT pg_wal_lsn_diff(%s::pg_lsn, %s::pg_lsn);", (lsn1, lsn0)
                )
                wal_write_bytes = int(cur.fetchone()[0])
                cur.execute("SET synchronous_commit = on;")

            with conn.cursor() as cur:
                # Ryd op: fjern de indsatte rækker og gendan de opdaterede
                cur.execute("DELETE FROM trips WHERE trip_id > 500000;")
                cur.execute("""
                    UPDATE trips t
                    SET started_at = b.started_at,
                        price_dkk = b.price_dkk,
                        status = b.status
                    FROM trips_wl_upd_bak b
                    WHERE t.trip_id = b.trip_id;
                    """)

            writes_by_mode[mode].append(
                {
                    "insert_5k_ms": round(ins_ms, 2),
                    "update_2k_ms": round(upd_ms, 2),
                    "wal_write_mb": round(wal_write_bytes / (1024 * 1024), 2),
                }
            )
            print(
                f"  kørsel {trial + 1}/{write_trials} {mode:13s}: INS={ins_ms:8.2f} ms | UPD={upd_ms:8.2f} ms"
            )

    read_rounds = 10
    for mode in modes:
        sizes = setup_by_mode[mode]["sizes"]
        read_results = reads_by_mode[mode]
        trials = writes_by_mode[mode]
        ins_ms = statistics.median(t["insert_5k_ms"] for t in trials)
        upd_ms = statistics.median(t["update_2k_ms"] for t in trials)
        wal_write_mb = round(statistics.median(t["wal_write_mb"] for t in trials), 2)

        single_round_read_ms = round(
            sum(v["execution_time_ms"] for v in read_results.values()), 3
        )
        total_read_ms = round(
            sum(sum(v["all_exec_ms"]) for v in read_results.values()), 2
        )
        total_write_ms = round(ins_ms + upd_ms, 2)
        total_workload_ms = round(total_read_ms + total_write_ms, 2)
        res[mode] = {
            "total_index_count_incl_pk": setup_by_mode[mode]["idx_count"],
            "heap_mb": round(sizes["heap_bytes"] / (1024 * 1024), 2),
            "indexes_mb": round(sizes["indexes_bytes"] / (1024 * 1024), 2),
            "total_mb": round(sizes["total_bytes"] / (1024 * 1024), 2),
            "reads": read_results,
            "read_rounds": read_rounds,
            "read_query_count": len(queries) * read_rounds,
            "single_round_read_ms": single_round_read_ms,
            "write_trials": write_trials,
            "write_trial_details": trials,
            "W1_insert_5k_ms": round(ins_ms, 2),
            "W2_update_2k_ms": round(upd_ms, 2),
            "wal_write_mb": wal_write_mb,
            "total_read_ms": total_read_ms,
            "total_write_ms": total_write_ms,
            "total_workload_ms": total_workload_ms,
        }
        print(
            f"  {mode:13s}: idx={res[mode]['indexes_mb']:6.2f} MB | "
            f"reads({len(queries) * read_rounds}q)={total_read_ms:8.2f} ms (1r={single_round_read_ms:6.2f}) | "
            f"writes(median af {write_trials})={total_write_ms:7.2f} ms | "
            f"WAL={wal_write_mb:5.2f} MB | total={total_workload_ms:8.2f} ms"
        )

    if not (
        res["optimized"]["single_round_read_ms"]
        < res["baseline"]["single_round_read_ms"]
    ):
        print("ADVARSEL:", "Optimized must beat baseline on 1-round reads")
    if not (res["optimized"]["total_read_ms"] < res["baseline"]["total_read_ms"]):
        print("ADVARSEL:", "Optimized must beat baseline on 40q reads")
    if not (
        res["optimized"]["total_workload_ms"] < res["baseline"]["total_workload_ms"]
    ):
        print("ADVARSEL:", "Optimized must beat baseline total")
    if not (res["optimized"]["indexes_mb"] < res["over_indexed"]["indexes_mb"]):
        print("ADVARSEL:", "Optimized must use less index space than over_indexed")
    if not (res["optimized"]["total_write_ms"] < res["over_indexed"]["total_write_ms"]):
        print("ADVARSEL:", "Optimized must write faster than over_indexed")
    if not (res["optimized"]["wal_write_mb"] < res["over_indexed"]["wal_write_mb"]):
        print("ADVARSEL:", "Optimized must generate less WAL than over_indexed")
    if not (
        res["optimized"]["total_workload_ms"] < res["over_indexed"]["total_workload_ms"]
    ):
        print("ADVARSEL:", "Optimized must beat over_indexed total")

    with conn.cursor() as cur:
        cur.execute("DROP TABLE IF EXISTS trips_wl_ins_src, trips_wl_upd_bak;")
        drop_secondary_indexes(cur)
        execute_sql_script(cur, optimized_sql)
        cur.execute("SELECT COUNT(*) FROM trips;")
        final_rows = int(cur.fetchone()[0])
        res["final_persisted_trip_rows"] = final_rows
        cur.execute("""
            SELECT indexname, pg_size_pretty(pg_relation_size(indexname::regclass))
            FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = 'trips'
            ORDER BY indexname;
            """)
        res["final_persisted_indexes"] = [
            {"indexname": r[0], "size": r[1]} for r in cur.fetchall()
        ]

    return res


# Skriver nøgletallene til results/summary.md
def write_summary_markdown(results: dict[str, Any]) -> None:
    lines: list[str] = ["# AarhusBike Chapter 14 Benchmark Summary\n"]

    e1 = results["exp1"]
    lines.append("## Exp 1: Baseline vs B+-Tree & Selectivity Sweep")
    lines.append(
        f"- Trips heap: {e1 ['baseline_sizes']['heap_bytes']/(1024 *1024 ):.2f} MB"
    )
    lines.append(
        f"- Point lookup (`tracking_code`): Baseline `{e1 ['point_baseline']['execution_time_ms']} ms` "
        f"({e1 ['point_baseline']['total_blocks']} blks, {e1 ['point_baseline']['node_types']}) -> "
        f"B+-tree `{e1 ['point_btree']['execution_time_ms']} ms` "
        f"({e1 ['point_btree']['total_blocks']} blks, {e1 ['point_btree']['node_types']})"
    )
    lines.append(
        f"- 1-day range (`started_at`): Baseline `{e1 ['range_1d_baseline']['execution_time_ms']} ms` -> "
        f"B+-tree `{e1 ['range_1d_btree']['execution_time_ms']} ms` "
        f"({e1 ['range_1d_btree']['total_blocks']} blks, {e1 ['range_1d_btree']['node_types']})"
    )
    for k in ("internals_started_at", "internals_tracking"):
        it = e1[k]
        lines.append(
            f"- `{it ['index_name']}`: height={it ['tree_height_levels']} (metap level={it ['metap_level']}), "
            f"theory <= {it ['theoretical_max_height']}, leaf_pages={it ['leaf_pages']}, "
            f"internal_pages={it ['internal_pages']}, density={it ['avg_leaf_density_pct']}%, "
            f"size={it ['index_size_mb']} MB, est_fanout_n={it ['est_max_fanout_n']}"
        )
    lines.append("\n| Target Sel | Actual Sel (%) | Rows | Time (ms) | Blocks | Plan |")
    lines.append("|---|---:|---:|---:|---:|---|")
    for s in e1["selectivity_sweep"]:
        lines.append(
            f"| {s ['target_selectivity']} | {s ['actual_selectivity_pct']} | {s ['actual_rows']} | "
            f"{s ['execution_time_ms']} | {s ['total_blocks']} | {', '.join (s ['node_types'])} |"
        )

    e2 = results["exp2"]
    lines.append("\n## Exp 2: Clustering & Bulk Loading")
    lines.append(
        f"- 2A Correlation: `started_at` {e2 ['correlation_before']['started_at']} -> {e2 ['correlation_after']['started_at']} | "
        f"`price_dkk` {e2 ['correlation_before']['price_dkk']} -> {e2 ['correlation_after']['price_dkk']}"
    )
    lines.append(
        f"- 2A `started_at` 1%: `{e2 ['started_1pct_before_cluster']['execution_time_ms']} ms` ({e2 ['started_1pct_before_cluster']['total_blocks']} blks) -> "
        f"`{e2 ['started_1pct_after_cluster']['execution_time_ms']} ms` ({e2 ['started_1pct_after_cluster']['total_blocks']} blks)"
    )
    lines.append(
        f"- 2A `price_dkk` ~1% (secondary): `{e2 ['price_1pct_before_cluster']['execution_time_ms']} ms` ({e2 ['price_1pct_before_cluster']['total_blocks']} blks) -> "
        f"`{e2 ['price_1pct_after_cluster']['execution_time_ms']} ms` ({e2 ['price_1pct_after_cluster']['total_blocks']} blks)"
    )
    b = e2["exp2b_bulk"]
    lines.append(
        f"- 2B Bulk 100k: Row-by-row `{b ['method1_row_by_row_indexed']['total_time_s']}s` (density track={b ['method1_row_by_row_indexed']['track_stats']['avg_leaf_density_pct']}%, start={b ['method1_row_by_row_indexed']['start_stats']['avg_leaf_density_pct']}%) | "
        f"COPY pre-indexed `{b ['method2_copy_preindexed']['total_time_s']}s` | "
        f"COPY then build `{b ['method3_copy_then_build']['total_time_s']}s` (density track={b ['method3_copy_then_build']['track_stats']['avg_leaf_density_pct']}%, start={b ['method3_copy_then_build']['start_stats']['avg_leaf_density_pct']}%)"
    )

    e3 = results["exp3"]
    lines.append("\n## Exp 3: Multiple-Key, Composite Prefix, Covering & FK Join")
    lines.append(
        f"- 3A: Baseline `{e3 ['exp3a_baseline']['execution_time_ms']} ms` | "
        f"BitmapAnd `{e3 ['exp3a_bitmap_and']['execution_time_ms']} ms` ({e3 ['exp3a_bitmap_and']['node_types']}, {e3 ['exp3a_separate_sizes_mb']} MB) | "
        f"Composite `{e3 ['exp3a_composite']['execution_time_ms']} ms` ({e3 ['exp3a_composite']['node_types']}, {e3 ['exp3a_composite_size_mb']} MB)"
    )
    lines.append(
        f"- 3B Prefix: Good `{e3 ['exp3b_composite_good_prefix']['execution_time_ms']} ms` ({e3 ['exp3b_composite_good_prefix']['total_blocks']} blks, {e3 ['exp3b_composite_good_prefix']['node_types']}) vs "
        f"Bad `{e3 ['exp3b_composite_bad_prefix']['execution_time_ms']} ms` ({e3 ['exp3b_composite_bad_prefix']['total_blocks']} blks, {e3 ['exp3b_composite_bad_prefix']['node_types']})"
    )
    lines.append(
        f"- 3C Covering Proj: Non-cov `{e3 ['exp3c_noncovering_proj']['execution_time_ms']} ms` ({e3 ['exp3c_noncovering_proj']['total_blocks']} blks, {e3 ['exp3c_noncovering_proj']['node_types']}) vs "
        f"Covering `{e3 ['exp3c_covering_proj']['execution_time_ms']} ms` ({e3 ['exp3c_covering_proj']['total_blocks']} blks, {e3 ['exp3c_covering_proj']['node_types']}, Heap Fetches={e3 ['exp3c_covering_proj']['heap_fetches']})"
    )
    lines.append(
        f"- 3C Covering Agg: Non-cov `{e3 ['exp3c_noncovering_agg']['execution_time_ms']} ms` ({e3 ['exp3c_noncovering_agg']['total_blocks']} blks) vs "
        f"Covering `{e3 ['exp3c_covering_agg']['execution_time_ms']} ms` ({e3 ['exp3c_covering_agg']['total_blocks']} blks, Heap Fetches={e3 ['exp3c_covering_agg']['heap_fetches']}); "
        f"Size: {e3 ['exp3b_composite_size_mb']} MB -> {e3 ['exp3c_covering_size_mb']} MB"
    )
    lines.append(
        f"- 3D FK Join: No index `{e3 ['exp3d_without_fk_index']['execution_time_ms']} ms` ({e3 ['exp3d_without_fk_index']['node_types']}) vs "
        f"With FK index `{e3 ['exp3d_with_fk_index']['execution_time_ms']} ms` ({e3 ['exp3d_with_fk_index']['node_types']})"
    )

    e4 = results["exp4"]
    lines.append(
        "\n## Exp 4: Write & Space Overhead (200k base rows, median of 3 runs)"
    )
    lines.append(
        "| Config | Indexes (MB) | Insert 20k (s) | Update 10k (s) | Delete 10k (s) | VACUUM (s) | Total Write (s) | Incl VACUUM (s) | WAL Write (MB) | WAL Incl VAC (MB) |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|")
    for k in ("0_indexes", "2_indexes", "7_indexes"):
        d = e4[k]
        lines.append(
            f"| {k } | {d ['indexes_mb']} | {d ['insert_20k_s']} | {d ['update_10k_s']} | {d ['delete_10k_s']} | {d ['vacuum_cleanup_s']} | {d ['total_write_s']} | {d ['total_write_incl_vacuum_s']} | {d ['wal_write_mb']} | {d ['wal_incl_vacuum_mb']} |"
        )

    fw = results["final_workload"]
    lines.append("\n## Final Mixed Workload (500k rows: 40 reads + 7,000 writes)")
    lines.append(
        "| Config | Indexes | Index Size (MB) | 1-round (ms) | Reads 40q (ms) | Writes Sum (ms) | WAL (MB) | Total (ms) |"
    )
    lines.append("|---|---:|---:|---:|---:|---:|---:|---:|")
    for m in ("baseline", "over_indexed", "optimized"):
        d = fw[m]
        lines.append(
            f"| {m } | {d ['total_index_count_incl_pk']} | {d ['indexes_mb']} | {d ['single_round_read_ms']} | {d ['total_read_ms']} | {d ['total_write_ms']} | {d ['wal_write_mb']} | {d ['total_workload_ms']} |"
        )

    SUMMARY_OUT.write_text("\n".join(lines) + "\n", encoding="utf-8")


def main() -> None:
    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    t_all = time.perf_counter()

    with get_connection(autocommit=True) as conn:
        exp1 = run_exp1(conn)
        exp3 = run_exp3(conn)
        exp2 = run_exp2(conn)
        exp4 = run_exp4(conn)
        final_workload = run_final_workload(conn)
        results = {
            "exp1": exp1,
            "exp2": exp2,
            "exp3": exp3,
            "exp4": exp4,
            "final_workload": final_workload,
        }

    results["total_benchmark_wall_s"] = round(time.perf_counter() - t_all, 2)
    JSON_OUT.write_text(json.dumps(results, indent=2), encoding="utf-8")
    write_summary_markdown(results)
    print(f"\nAll experiments finished in {results ['total_benchmark_wall_s']}s.")
    print(f"Saved JSON to {JSON_OUT }")
    print(f"Saved summary to {SUMMARY_OUT }")


if __name__ == "__main__":
    main()
