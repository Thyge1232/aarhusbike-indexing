# AarhusBike Indexing: Eksamensprojekt i Databasesystemer (Kapitel 14)

Projektet tester B+-træ-indeksering i PostgreSQL 17 ud fra Chapter 14: *Indexing* i *Database System Concepts, 7th Ed.* De fire eksperimenter og den samlede evaluering kører på den deterministiske AarhusBike-database (500 stationer, 50.000 brugere og 500.000 cykelture).

## Projektstruktur

```text
aarhusbike-indexing/
├── docker-compose.yml              # PostgreSQL 17 i Docker (port 5433)
├── requirements.txt                # Python-pakker (psycopg, numpy, matplotlib)
├── README.md                       # Opsætnings- og kørselsvejledning
├── Deklaration_for_anvendt_GAI.pdf # GAI-deklaration (AU-bilag)
├── sql/
│   ├── 01_schema.sql               # Skema og udvidelser (pageinspect, pgstattuple)
│   └── 02_optimized_indexes.sql    # Endelig indeksopsætning, CLUSTER og VACUUM
├── scripts/
│   ├── db_config.py                # DB-konfiguration fra PG*-miljøvariabler
│   ├── setup_db.py                 # Deterministisk datagenerator (seed=42) og COPY-indlæsning
│   ├── run_experiments.py          # Benchmark med EXPLAIN (ANALYZE, BUFFERS)
│   └── generate_charts.py          # Tegner de 4 figurer (.pdf og .png) ud fra JSON-målinger
├── results/
│   ├── benchmark_results.json      # Rå måledata fra alle eksperimenter
│   └── summary.md                  # Automatisk genereret nøgletalsoversigt
└── report/
    ├── figures/                    # De 4 figurer i PDF
    └── rapport.tex / rapport.pdf   # Dansk eksamensrapport
```

## Opsætning af databasen

### Mulighed A: Docker Compose
```bash
docker compose up -d
```
Sæt adgangskoden, så Python-scripts matcher Docker-containeren:
- PowerShell: `$env:PGPASSWORD="aarhusbike_dev"`
- Bash: `export PGPASSWORD=aarhusbike_dev`

### Mulighed B: Lokal eller portabel PostgreSQL 17
Kør PostgreSQL 17 på `127.0.0.1:5433` (eller sæt `PGHOST`, `PGPORT`, `PGDATABASE`, `PGUSER`, `PGPASSWORD`), og opret databasen `aarhusbike`:
```bash
createdb -h 127.0.0.1 -p 5433 -U postgres aarhusbike
```
Sæt `max_parallel_workers_per_gather = 0` i `postgresql.conf` for samme enkelttrådede målinger.

## Kørsel af opsætning, eksperimenter og figurer

1. Installér Python-pakker:
   ```bash
   pip install -r requirements.txt
   ```
2. Opret skema og indlæs 500.000 rækker med `COPY`:
   ```bash
   python scripts/setup_db.py
   ```
3. Kør hele benchmark-suiten (`EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON)`):
   ```bash
   python scripts/run_experiments.py
   ```
   Når kørslen er færdig, står `aarhusbike` med 500.000 rækker, 4 B+-træ-indekser inkl. primærnøglen, fysisk `CLUSTER` efter `started_at` og `VACUUM ANALYZE`.
   *(Kør [sql/02_optimized_indexes.sql](sql/02_optimized_indexes.sql) direkte, hvis du kun vil oprette de endelige indekser.)*
4. Generér de 4 figurer til rapporten:
   ```bash
   python scripts/generate_charts.py
   ```

## Endelig indeksopsætning (`sql/02_optimized_indexes.sql`)

| Indeksnavn | Type & definition | Begrundelse fra kapitel 14 |
|---|---|---|
| `trips_pkey` | `B+-tree (trip_id)` | Oprettes automatisk for primærnøglen |
| `idx_trips_tracking_btree` | `B+-tree (tracking_code)` | Punktopslag på 40-tegns sporingskode |
| `idx_trips_user_started_cov` | `B+-tree (user_id, started_at) INCLUDE (price_dkk)` | FK-join, prefix-opslag og svar uden tabelopslag (`Index-Only Scan`) |
| `idx_trips_started_at` | `B+-tree (started_at)` | Tidsintervaller og sorteringsnøgle for fysisk `CLUSTER` |
