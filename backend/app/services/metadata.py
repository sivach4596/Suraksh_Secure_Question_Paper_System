import json
from pathlib import Path

from ..config import settings
from .database import connect_database

try:
    import psycopg
except ImportError:  # pragma: no cover
    psycopg = None


class MetadataStore:
    """PostgreSQL metadata store with JSON fallback for local development."""

    def __init__(self):
        self.fallback_path = Path(settings.storage_dir) / "metadata.json"
        self.fallback_path.parent.mkdir(parents=True, exist_ok=True)
        self.use_postgres = False

        if psycopg is not None:
            try:
                with connect_database(connect_timeout=5) as conn:
                    conn.execute(
                        """
                        CREATE TABLE IF NOT EXISTS secure_papers (
                            paper_id TEXT PRIMARY KEY,
                            exam_name TEXT NOT NULL,
                            question_count INTEGER NOT NULL,
                            source_numbers JSONB NOT NULL,
                            storage_path TEXT NOT NULL,
                            metadata JSONB NOT NULL,
                            created_at TIMESTAMPTZ DEFAULT NOW()
                        )
                        """
                    )
                    conn.commit()

                self.use_postgres = True

            except Exception as exc:
                if settings.app_env == "development":
                    raise RuntimeError(
                        "Could not connect to the configured local development PostgreSQL database."
                    ) from exc
                self.use_postgres = False

    @property
    def mode(self):
        return "postgresql" if self.use_postgres else "json-fallback"

    def _read_fallback(self):
        if not self.fallback_path.exists():
            return {}

        return json.loads(
            self.fallback_path.read_text(encoding="utf-8")
        )

    def _write_fallback(self, data):
        self.fallback_path.write_text(
            json.dumps(data, indent=2),
            encoding="utf-8"
        )

    def save(
        self,
        paper_id,
        exam_name,
        question_count,
        source_numbers,
        object_name,
        metadata
    ):
        if self.use_postgres:
            with connect_database() as conn:
                conn.execute(
                    """
                    INSERT INTO secure_papers
                    (
                        paper_id,
                        exam_name,
                        question_count,
                        source_numbers,
                        storage_path,
                        metadata
                    )
                    VALUES (%s, %s, %s, %s::jsonb, %s, %s::jsonb)

                    ON CONFLICT (paper_id) DO UPDATE SET
                        metadata = EXCLUDED.metadata,
                        storage_path = EXCLUDED.storage_path
                    """,
                    (
                        paper_id,
                        exam_name,
                        question_count,
                        json.dumps(source_numbers),
                        object_name,
                        json.dumps(metadata),
                    ),
                )
                conn.commit()

            return

        data = self._read_fallback()

        data[paper_id] = {
            "paper_id": paper_id,
            "exam_name": exam_name,
            "question_count": question_count,
            "source_numbers": source_numbers,
            "storage_path": object_name,
            "metadata": metadata,
        }

        self._write_fallback(data)

    def get(self, paper_id):
        if self.use_postgres:
            with connect_database() as conn:
                row = conn.execute(
                    """
                    SELECT
                        paper_id,
                        exam_name,
                        question_count,
                        source_numbers,
                        storage_path,
                        metadata
                    FROM secure_papers
                    WHERE paper_id = %s
                    """,
                    (paper_id,),
                ).fetchone()

            if not row:
                return None

            return {
                "paper_id": row[0],
                "exam_name": row[1],
                "question_count": row[2],
                "source_numbers": row[3],
                "storage_path": row[4],
                "metadata": row[5],
            }

        return self._read_fallback().get(paper_id)
