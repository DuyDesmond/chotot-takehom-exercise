from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    database_url: str
    seed_dir: Path
    port: int = 8080
    worker_concurrency: int = 2
    worker_poll_interval_seconds: float = 0.05
    worker_lease_seconds: int = 30
    max_job_attempts: int = 5

    @classmethod
    def from_env(cls) -> Settings:
        return cls(
            database_url=os.environ.get(
                "DATABASE_URL",
                "postgresql://moderation:moderation@localhost:5432/moderation",
            ),
            seed_dir=Path(os.environ.get("SEED_DIR", "seed")),
            port=int(os.environ.get("PORT", "8080")),
            worker_concurrency=int(os.environ.get("WORKER_CONCURRENCY", "2")),
            worker_poll_interval_seconds=float(
                os.environ.get("WORKER_POLL_INTERVAL_SECONDS", "0.05")
            ),
            worker_lease_seconds=int(os.environ.get("WORKER_LEASE_SECONDS", "30")),
            max_job_attempts=int(os.environ.get("MAX_JOB_ATTEMPTS", "5")),
        )
