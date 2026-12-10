# AarhusBike Chapter 14 Benchmark Summary

## Exp 1: Baseline vs B+-Tree & Selectivity Sweep
- Trips heap: 105.58 MB
- Point lookup (`tracking_code`): Baseline `43.449 ms` (13514 blks, ['Seq Scan']) -> B+-tree `0.015 ms` (4 blks, ['Index Scan'])
- 1-day range (`started_at`): Baseline `39.625 ms` -> B+-tree `0.335 ms` (483 blks, ['Bitmap Heap Scan', 'Bitmap Index Scan'])
- `idx_trips_started_at`: height=3 (metap level=2), theory <= 3, leaf_pages=1367, internal_pages=6, density=89.98%, size=10.73 MB, est_fanout_n=406
- `idx_trips_tracking_btree`: height=3 (metap level=2), theory <= 4, leaf_pages=4099, internal_pages=45, density=90.56%, size=32.38 MB, est_fanout_n=135

| Target Sel | Actual Sel (%) | Rows | Time (ms) | Blocks | Plan |
|---|---:|---:|---:|---:|---|
| 0.002% | 0.003 | 16 | 0.024 | 19 | Bitmap Heap Scan, Bitmap Index Scan |
| 0.01% | 0.012 | 59 | 0.048 | 63 | Bitmap Heap Scan, Bitmap Index Scan |
| 0.05% | 0.047 | 236 | 0.131 | 239 | Bitmap Heap Scan, Bitmap Index Scan |
| 0.5% | 0.472 | 2360 | 1.583 | 2190 | Bitmap Heap Scan, Bitmap Index Scan |
| 2% | 2.013 | 10065 | 6.801 | 7136 | Bitmap Heap Scan, Bitmap Index Scan |
| 5% | 4.963 | 24814 | 13.205 | 11528 | Bitmap Heap Scan, Bitmap Index Scan |
| 15% | 14.913 | 74567 | 28.543 | 13693 | Bitmap Heap Scan, Bitmap Index Scan |
| 40% | 40.027 | 200136 | 59.119 | 14064 | Bitmap Heap Scan, Bitmap Index Scan |
| 65% | 64.651 | 323254 | 60.272 | 13514 | Seq Scan |

## Exp 2: Clustering & Bulk Loading
- 2A Correlation: `started_at` -0.00247 -> 1.0 | `price_dkk` 0.00317 -> -0.0005
- 2A `started_at` 1%: `3.798 ms` (4018 blks) -> `0.795 ms` (145 blks)
- 2A `price_dkk` ~1% (secondary): `4.199 ms` (4459 blks) -> `4.03 ms` (4438 blks)
- 2B Bulk 100k: Row-by-row `1.466s` (density track=68.0%, start=77.2%) | COPY pre-indexed `1.058s` | COPY then build `0.665s` (density track=90.54%, start=89.82%)

## Exp 3: Multiple-Key, Composite Prefix, Covering & FK Join
- 3A: Baseline `44.367 ms` | BitmapAnd `4.519 ms` (['Bitmap Heap Scan', 'BitmapAnd', 'Bitmap Index Scan'], 6.71 MB) | Composite `1.093 ms` (['Index Scan'], 3.4 MB)
- 3B Prefix: Good `0.022 ms` (10 blks, ['Bitmap Heap Scan', 'Bitmap Index Scan']) vs Bad `5.076 ms` (1169 blks, ['Bitmap Heap Scan', 'Bitmap Index Scan'])
- 3C Covering Proj: Non-cov `0.023 ms` (12 blks, ['Bitmap Heap Scan', 'Bitmap Index Scan']) vs Covering `0.014 ms` (4 blks, ['Index Only Scan'], Heap Fetches=0)
- 3C Covering Agg: Non-cov `0.035 ms` (14 blks) vs Covering `0.021 ms` (4 blks, Heap Fetches=0); Size: 15.06 MB -> 19.36 MB
- 3D FK Join: No index `60.361 ms` (['Hash Join', 'Seq Scan', 'Hash', 'Index Scan']) vs With FK index `0.035 ms` (['Nested Loop', 'Index Scan', 'Bitmap Heap Scan', 'Bitmap Index Scan'])

## Exp 4: Write & Space Overhead (200k base rows, median of 3 runs)
| Config | Indexes (MB) | Insert 20k (s) | Update 10k (s) | Delete 10k (s) | VACUUM (s) | Total Write (s) | Incl VACUUM (s) | WAL Write (MB) | WAL Incl VAC (MB) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| 0_indexes | 4.3 | 0.031 | 0.185 | 0.068 | 0.057 | 0.284 | 0.341 | 48.06 | 50.37 |
| 2_indexes | 23.31 | 0.315 | 0.38 | 0.047 | 0.076 | 0.742 | 0.818 | 76.96 | 80.13 |
| 7_indexes | 36.01 | 0.548 | 0.607 | 0.061 | 0.083 | 1.216 | 1.299 | 99.52 | 103.36 |

## Final Mixed Workload (500k rows: 40 reads + 7,000 writes)
| Config | Indexes | Index Size (MB) | 1-round (ms) | Reads 40q (ms) | Writes Sum (ms) | WAL (MB) | Total (ms) |
|---|---:|---:|---:|---:|---:|---:|---:|
| baseline | 1 | 10.73 | 198.747 | 2048.91 | 201.27 | 28.04 | 2250.18 |
| over_indexed | 8 | 90.82 | 3.029 | 29.24 | 3465.37 | 91.93 | 3494.61 |
| optimized | 4 | 73.21 | 1.075 | 10.42 | 793.77 | 78.7 | 804.19 |
