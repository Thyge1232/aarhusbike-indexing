-- Punktopslag på sporingskode
CREATE INDEX IF NOT EXISTS idx_trips_tracking_btree
    ON trips USING btree (tracking_code);

-- En brugers ture efter dato; price_dkk ligger med i bladene, så tabellen ikke skal læses
CREATE INDEX IF NOT EXISTS idx_trips_user_started_cov
    ON trips USING btree (user_id, started_at) INCLUDE (price_dkk);

-- Datointervaller og sorteringsnøgle for CLUSTER
CREATE INDEX IF NOT EXISTS idx_trips_started_at
    ON trips USING btree (started_at);

-- Sortér tabellen fysisk efter starttid
CLUSTER trips USING idx_trips_started_at;

-- Opdatér statistik og synlighedskort (kræves for Index Only Scan)
VACUUM ANALYZE;
