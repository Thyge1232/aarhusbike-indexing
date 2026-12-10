-- Udvidelser til at se ind i B+-træerne (højde, sider, fyldning)
CREATE EXTENSION IF NOT EXISTS pageinspect;
CREATE EXTENSION IF NOT EXISTS pgstattuple;

-- Starter forfra, så scriptet kan køres igen
DROP TABLE IF EXISTS trips, users, stations CASCADE;

CREATE TABLE stations (
    station_id   INT PRIMARY KEY,
    station_name TEXT NOT NULL,
    district     TEXT NOT NULL
);

CREATE TABLE users (
    user_id         INT PRIMARY KEY,
    email           TEXT UNIQUE NOT NULL,
    membership_tier VARCHAR(16) NOT NULL,
    region          VARCHAR(32) NOT NULL,
    created_at      TIMESTAMP NOT NULL
);

-- Hovedtabel: 500.000 cykelture
CREATE TABLE trips (
    trip_id       BIGSERIAL PRIMARY KEY,
    user_id       INT NOT NULL REFERENCES users(user_id),
    station_id    INT NOT NULL REFERENCES stations(station_id),
    status        VARCHAR(16) NOT NULL,
    bike_type     VARCHAR(16) NOT NULL,
    tracking_code TEXT NOT NULL,
    started_at    TIMESTAMP NOT NULL,
    duration_min  INT NOT NULL,
    price_dkk     NUMERIC(8,2) NOT NULL,
    route_summary TEXT NOT NULL
);
