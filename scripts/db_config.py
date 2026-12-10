import os
from dataclasses import dataclass
import psycopg


# Forbindelse fra PG*-miljøvariabler; standardværdierne passer til docker-compose.yml
@dataclass(frozen=True)
class DbConfig:
    host: str = os.environ.get("PGHOST", "127.0.0.1")
    port: int = int(os.environ.get("PGPORT", "5433"))
    dbname: str = os.environ.get("PGDATABASE", "aarhusbike")
    user: str = os.environ.get("PGUSER", "postgres")
    password: str = os.environ.get("PGPASSWORD", "")

    def conninfo(self) -> str:
        parts = [
            f"host={self .host }",
            f"port={self .port }",
            f"dbname={self .dbname }",
            f"user={self .user }",
        ]
        if self.password:
            parts.append(f"password={self .password }")
        return " ".join(parts)


def get_connection(autocommit: bool = False) -> psycopg.Connection:
    cfg = DbConfig()
    return psycopg.connect(cfg.conninfo(), autocommit=autocommit)
