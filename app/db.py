from __future__ import annotations

import re
from pathlib import Path
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

import psycopg
from flask import current_app, g

DatabaseError = psycopg.Error

_AUTO_RETURNING_PK = {
    "dim_annotation": "annotation_id",
}


class DbRow:
    """Compatibility row object supporting row['col'], row[0] and dict(row)."""

    def __init__(self, columns: Sequence[str], values: Sequence[Any]) -> None:
        self._columns = tuple(columns)
        self._values = tuple(values)
        self._index = {name: idx for idx, name in enumerate(self._columns)}

    def __getitem__(self, key: str | int) -> Any:
        if isinstance(key, int):
            return self._values[key]
        return self._values[self._index[key]]

    def __iter__(self) -> Iterator[Any]:
        return iter(self._values)

    def __len__(self) -> int:
        return len(self._columns)

    def keys(self):
        return self._columns

    def values(self):
        return self._values

    def items(self):
        return tuple((column, self._values[idx]) for idx, column in enumerate(self._columns))

    def __repr__(self) -> str:
        payload = ", ".join(f"{column}={self._values[idx]!r}" for idx, column in enumerate(self._columns))
        return f"DbRow({payload})"


class PostgresCursorWrapper:
    def __init__(
        self,
        cursor: Any,
        *,
        prefetched_rows: Sequence[Sequence[Any]] | None = None,
        lastrowid: Any = None,
    ) -> None:
        self._cursor = cursor
        self._prefetched_rows = list(prefetched_rows or [])
        self.lastrowid = lastrowid
        self._columns = tuple(column.name for column in (cursor.description or ()))

    @property
    def description(self):
        if not self._columns:
            return None
        return [(column, None, None, None, None, None, None) for column in self._columns]

    @property
    def rowcount(self) -> int:
        return self._cursor.rowcount

    def _wrap_row(self, row: Sequence[Any] | None) -> DbRow | None:
        if row is None:
            self.close()
            return None
        return DbRow(self._columns, row)

    def fetchone(self) -> DbRow | None:
        if self._prefetched_rows:
            return self._wrap_row(self._prefetched_rows.pop(0))
        return self._wrap_row(self._cursor.fetchone())

    def fetchmany(self, size: int | None = None) -> list[DbRow]:
        remaining = size if size is not None else 1
        rows: list[Sequence[Any]] = []

        if remaining > 0 and self._prefetched_rows:
            rows.extend(self._prefetched_rows[:remaining])
            self._prefetched_rows = self._prefetched_rows[remaining:]
            remaining -= len(rows)

        if remaining > 0:
            rows.extend(self._cursor.fetchmany(remaining))

        if not rows:
            self.close()
            return []

        return [DbRow(self._columns, row) for row in rows]

    def fetchall(self) -> list[DbRow]:
        rows = list(self._prefetched_rows)
        self._prefetched_rows = []
        rows.extend(self._cursor.fetchall())
        self.close()
        return [DbRow(self._columns, row) for row in rows]

    def __iter__(self) -> Iterator[DbRow]:
        while True:
            row = self.fetchone()
            if row is None:
                break
            yield row

    def close(self) -> None:
        if self._cursor is not None and not self._cursor.closed:
            self._cursor.close()

    def __del__(self) -> None:  # pragma: no cover - best effort cleanup
        try:
            self.close()
        except Exception:
            pass


class PostgresConnectionWrapper:
    def __init__(self, dsn: str) -> None:
        if psycopg is None:
            raise RuntimeError(
                "PostgreSQL support requires psycopg. Install `psycopg[binary]` first."
            )
        self._connection = psycopg.connect(dsn)

    def _translate_placeholders(self, sql: str) -> str:
        result: list[str] = []
        in_single = False
        in_double = False
        index = 0

        while index < len(sql):
            char = sql[index]

            if char == "'" and not in_double:
                if in_single and index + 1 < len(sql) and sql[index + 1] == "'":
                    result.append("''")
                    index += 2
                    continue
                in_single = not in_single
                result.append(char)
            elif char == '"' and not in_single:
                in_double = not in_double
                result.append(char)
            elif char == "?" and not in_single and not in_double:
                result.append("%s")
            else:
                result.append(char)
            index += 1

        return "".join(result)

    def _inject_returning_for_lastrowid(self, sql: str) -> tuple[str, str | None]:
        normalized = sql.strip().rstrip(";")
        if re.search(r"\breturning\b", normalized, flags=re.IGNORECASE):
            return normalized, None

        match = re.match(r"(?is)^insert\s+into\s+([a-zA-Z_][\w]*)\b", normalized)
        if not match:
            return normalized, None

        table_name = match.group(1)
        pk_column = _AUTO_RETURNING_PK.get(table_name)
        if pk_column is None:
            return normalized, None

        return f"{normalized} RETURNING {pk_column}", pk_column

    def execute(self, sql: str, params: Sequence[Any] | None = None) -> PostgresCursorWrapper:
        translated_sql = self._translate_placeholders(sql)
        final_sql, auto_returning_pk = self._inject_returning_for_lastrowid(translated_sql)
        cursor = self._connection.cursor()
        cursor.execute(final_sql, params)

        prefetched_rows: list[Sequence[Any]] = []
        lastrowid = None
        if auto_returning_pk is not None:
            first_row = cursor.fetchone()
            if first_row is not None:
                prefetched_rows.append(first_row)
                lastrowid = first_row[0]

        return PostgresCursorWrapper(
            cursor,
            prefetched_rows=prefetched_rows,
            lastrowid=lastrowid,
        )

    def executemany(self, sql: str, seq_of_params: Sequence[Sequence[Any]]) -> Any:
        translated_sql = self._translate_placeholders(sql)
        cursor = self._connection.cursor()
        cursor.executemany(translated_sql, seq_of_params)
        return cursor

    def commit(self) -> None:
        self._connection.commit()

    def rollback(self) -> None:
        self._connection.rollback()

    def close(self) -> None:
        self._connection.close()


def _connect_postgres(database_url: str) -> PostgresConnectionWrapper:
    return PostgresConnectionWrapper(database_url)


def get_db() -> PostgresConnectionWrapper:
    if "db" not in g:
        g.db = _connect_postgres(current_app.config["DATABASE_URL"])
    return g.db


def close_db(_error: Exception | None = None) -> None:
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


def run_migrations(config: Mapping[str, Any]) -> None:
    """Apply lightweight PostgreSQL migrations (add missing columns/tables)."""
    db_url = config.get("DATABASE_URL")
    if not db_url:
        return
    conn = psycopg.connect(db_url)
    try:
        cur = conn.cursor()

        # Acquire an advisory lock so only one worker runs migrations at a time.
        cur.execute("SELECT pg_advisory_lock(42)")

        # --- app_user + audit_log tables ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS app_user (
                user_id BIGSERIAL PRIMARY KEY,
                username TEXT NOT NULL UNIQUE,
                email TEXT NOT NULL UNIQUE,
                password_hash TEXT NOT NULL,
                display_name TEXT,
                role TEXT NOT NULL DEFAULT 'lecteur',
                is_active BOOLEAN NOT NULL DEFAULT TRUE,
                is_approved BOOLEAN NOT NULL DEFAULT FALSE,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
                updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS user_avatar (
                user_id BIGINT PRIMARY KEY REFERENCES app_user(user_id) ON DELETE CASCADE,
                image BYTEA NOT NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS audit_log (
                log_id BIGSERIAL PRIMARY KEY,
                user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                action TEXT NOT NULL,
                entity_type TEXT,
                entity_id TEXT,
                entity_label TEXT,
                details TEXT,
                ip_address TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP
            )
        """)

        # --- person tables ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_person (
                person_id BIGSERIAL PRIMARY KEY,
                person_name TEXT NOT NULL,
                person_slug TEXT NOT NULL UNIQUE,
                birth_date TEXT,
                death_date TEXT,
                birth_year INTEGER,
                death_year INTEGER,
                birth_city TEXT,
                birth_country TEXT,
                death_city TEXT,
                death_country TEXT,
                person_category TEXT NOT NULL DEFAULT 'autre',
                person_level INTEGER NOT NULL DEFAULT 2 CHECK (person_level IN (1, 2)),
                summary TEXT,
                biography TEXT,
                achievements TEXT,
                impact_population TEXT,
                source_text TEXT,
                annotation_id BIGINT REFERENCES dim_annotation(annotation_id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_person_location (
                person_location_id BIGSERIAL PRIMARY KEY,
                person_id BIGINT NOT NULL REFERENCES dim_person(person_id) ON DELETE CASCADE,
                city_id BIGINT REFERENCES dim_city(city_id) ON DELETE SET NULL,
                region TEXT,
                country TEXT,
                role TEXT NOT NULL DEFAULT 'residence'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_person_photo (
                person_photo_id BIGSERIAL PRIMARY KEY,
                person_id BIGINT NOT NULL REFERENCES dim_person(person_id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                object_key TEXT,
                storage_provider TEXT,
                mime_type TEXT,
                file_size BIGINT,
                checksum_sha256 TEXT,
                caption TEXT,
                source_url TEXT,
                attribution TEXT,
                is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                photo_order INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        # --- vw_person_summary view ---
        cur.execute("""
            CREATE OR REPLACE VIEW vw_person_summary AS
            SELECT
                p.person_id,
                p.person_name,
                p.person_slug,
                p.birth_date,
                p.death_date,
                p.birth_year,
                p.death_year,
                p.birth_city,
                p.birth_country,
                p.death_city,
                p.death_country,
                p.person_level,
                p.person_category,
                p.summary,
                p.created_at,
                COUNT(DISTINCT pl.person_location_id) AS location_count,
                COUNT(DISTINCT pp.person_photo_id) AS photo_count,
                STRING_AGG(DISTINCT COALESCE(dc.city_name, pl.region), ',') AS location_names
            FROM dim_person p
            LEFT JOIN dim_person_location pl ON pl.person_id = p.person_id
            LEFT JOIN dim_city dc ON dc.city_id = pl.city_id
            LEFT JOIN dim_person_photo pp ON pp.person_id = p.person_id
            GROUP BY
                p.person_id,
                p.person_name,
                p.person_slug,
                p.birth_date,
                p.death_date,
                p.birth_year,
                p.death_year,
                p.birth_city,
                p.birth_country,
                p.death_city,
                p.death_country,
                p.person_level,
                p.person_category,
                p.summary,
                p.created_at
        """)

        # --- dim_monument tables ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_monument (
                monument_id BIGSERIAL PRIMARY KEY,
                monument_name TEXT NOT NULL,
                monument_slug TEXT NOT NULL UNIQUE,
                construction_date TEXT,
                inauguration_date TEXT,
                construction_year INTEGER,
                demolition_year INTEGER,
                architect TEXT,
                architectural_style TEXT,
                height_meters NUMERIC,
                floors INTEGER,
                latitude NUMERIC,
                longitude NUMERIC,
                monument_category TEXT NOT NULL DEFAULT 'autre',
                monument_level INTEGER NOT NULL DEFAULT 2 CHECK (monument_level IN (1, 2)),
                summary TEXT,
                description TEXT,
                history TEXT,
                significance TEXT,
                source_text TEXT,
                annotation_id BIGINT REFERENCES dim_annotation(annotation_id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_monument_location (
                monument_location_id BIGSERIAL PRIMARY KEY,
                monument_id BIGINT NOT NULL REFERENCES dim_monument(monument_id) ON DELETE CASCADE,
                city_id BIGINT REFERENCES dim_city(city_id) ON DELETE SET NULL,
                region TEXT,
                country TEXT,
                role TEXT NOT NULL DEFAULT 'primary'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_monument_photo (
                monument_photo_id BIGSERIAL PRIMARY KEY,
                monument_id BIGINT NOT NULL REFERENCES dim_monument(monument_id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                object_key TEXT,
                storage_provider TEXT,
                mime_type TEXT,
                file_size BIGINT,
                checksum_sha256 TEXT,
                caption TEXT,
                source_url TEXT,
                attribution TEXT,
                is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                photo_order INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        # --- dim_monument latitude/longitude columns (must be before view) ---
        cur.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'dim_monument'",
        )
        _mon_cols = {row[0] for row in cur.fetchall()}
        if _mon_cols and "latitude" not in _mon_cols:
            cur.execute("ALTER TABLE dim_monument ADD COLUMN latitude NUMERIC")
        if _mon_cols and "longitude" not in _mon_cols:
            cur.execute("ALTER TABLE dim_monument ADD COLUMN longitude NUMERIC")

        # --- vw_monument_summary view ---
        cur.execute("""
            CREATE OR REPLACE VIEW vw_monument_summary AS
            SELECT
                m.monument_id,
                m.monument_name,
                m.monument_slug,
                m.construction_date,
                m.inauguration_date,
                m.construction_year,
                m.demolition_year,
                m.architect,
                m.architectural_style,
                m.height_meters,
                m.floors,
                m.monument_level,
                m.monument_category,
                m.summary,
                m.created_at,
                COUNT(DISTINCT ml.monument_location_id) AS location_count,
                COUNT(DISTINCT mp.monument_photo_id) AS photo_count,
                STRING_AGG(DISTINCT COALESCE(dc.city_name, ml.region), ',') AS location_names
            FROM dim_monument m
            LEFT JOIN dim_monument_location ml ON ml.monument_id = m.monument_id
            LEFT JOIN dim_city dc ON dc.city_id = ml.city_id
            LEFT JOIN dim_monument_photo mp ON mp.monument_id = m.monument_id
            GROUP BY
                m.monument_id,
                m.monument_name,
                m.monument_slug,
                m.construction_date,
                m.inauguration_date,
                m.construction_year,
                m.demolition_year,
                m.architect,
                m.architectural_style,
                m.height_meters,
                m.floors,
                m.latitude,
                m.longitude,
                m.monument_level,
                m.monument_category,
                m.summary,
                m.created_at
        """)


        # --- dim_legend tables ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_legend (
                legend_id BIGSERIAL PRIMARY KEY,
                legend_name TEXT NOT NULL,
                legend_slug TEXT NOT NULL UNIQUE,
                legend_type TEXT NOT NULL DEFAULT 'legende' CHECK (legend_type IN ('legende', 'inexplique')),
                legend_category TEXT NOT NULL DEFAULT 'origine_inconnue',
                legend_level INTEGER NOT NULL DEFAULT 2 CHECK (legend_level IN (1, 2)),
                date_reported TEXT,
                year_reported INTEGER,
                country TEXT,
                region TEXT,
                city_name TEXT,
                latitude NUMERIC,
                longitude NUMERIC,
                summary TEXT,
                description TEXT,
                history TEXT,
                evidence TEXT,
                source_text TEXT,
                annotation_id BIGINT REFERENCES dim_annotation(annotation_id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_legend_location (
                legend_location_id BIGSERIAL PRIMARY KEY,
                legend_id BIGINT NOT NULL REFERENCES dim_legend(legend_id) ON DELETE CASCADE,
                city_id BIGINT REFERENCES dim_city(city_id) ON DELETE SET NULL,
                region TEXT,
                country TEXT,
                role TEXT NOT NULL DEFAULT 'primary'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_legend_photo (
                legend_photo_id BIGSERIAL PRIMARY KEY,
                legend_id BIGINT NOT NULL REFERENCES dim_legend(legend_id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                object_key TEXT,
                storage_provider TEXT,
                mime_type TEXT,
                file_size BIGINT,
                checksum_sha256 TEXT,
                caption TEXT,
                source_url TEXT,
                attribution TEXT,
                is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                photo_order INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)

        # --- dim_legend country/region/city_name columns ---
        cur.execute(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'dim_legend'",
        )
        _leg_cols = {row[0] for row in cur.fetchall()}
        if _leg_cols and "country" not in _leg_cols:
            cur.execute("ALTER TABLE dim_legend ADD COLUMN country TEXT")
        if _leg_cols and "region" not in _leg_cols:
            cur.execute("ALTER TABLE dim_legend ADD COLUMN region TEXT")
        if _leg_cols and "city_name" not in _leg_cols:
            cur.execute("ALTER TABLE dim_legend ADD COLUMN city_name TEXT")

        # --- vw_legend_summary view ---
        cur.execute("DROP VIEW IF EXISTS vw_legend_summary")
        cur.execute("""
            CREATE VIEW vw_legend_summary AS
            SELECT
                l.legend_id,
                l.legend_name,
                l.legend_slug,
                l.legend_type,
                l.legend_category,
                l.legend_level,
                l.date_reported,
                l.year_reported,
                l.country,
                l.region,
                l.city_name,
                l.summary,
                l.created_at,
                COUNT(DISTINCT ll.legend_location_id) AS location_count,
                COUNT(DISTINCT lp.legend_photo_id) AS photo_count,
                STRING_AGG(DISTINCT COALESCE(dc.city_name, ll.region), ',') AS location_names
            FROM dim_legend l
            LEFT JOIN dim_legend_location ll ON ll.legend_id = l.legend_id
            LEFT JOIN dim_city dc ON dc.city_id = ll.city_id
            LEFT JOIN dim_legend_photo lp ON lp.legend_id = l.legend_id
            GROUP BY
                l.legend_id,
                l.legend_name,
                l.legend_slug,
                l.legend_type,
                l.legend_category,
                l.legend_level,
                l.date_reported,
                l.year_reported,
                l.country,
                l.region,
                l.city_name,
                l.summary,
                l.created_at
        """)

        # --- tracking columns on entity tables ---
        _tracking_tables = ["dim_city", "dim_country", "dim_region", "dim_event", "dim_person", "dim_monument", "dim_legend"]
        for tbl in _tracking_tables:
            # Check which columns exist
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s",
                (tbl,),
            )
            cols = {row[0] for row in cur.fetchall()}
            if not cols:
                continue  # table does not exist yet
            if "created_at" not in cols:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN created_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP")
            if "updated_at" not in cols:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN updated_at TIMESTAMPTZ DEFAULT CURRENT_TIMESTAMP")
            if "created_by_user_id" not in cols:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL")
            if "updated_by_user_id" not in cols:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL")

        # Backfill created_by_user_id with the first admin user where NULL
        admin_row = cur.execute(
            "SELECT user_id FROM app_user WHERE role = 'admin' ORDER BY user_id LIMIT 1"
        ).fetchone()

        # --- Add image_url column to all photo tables (direct download URL) ---
        _photo_tables = [
            "dim_city_photo", "dim_event_photo", "dim_person_photo",
            "dim_country_photo", "dim_region_photo", "dim_monument_photo",
            "dim_legend_photo",
        ]
        for ptbl in _photo_tables:
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s AND column_name = 'image_url'",
                (ptbl,),
            )
            if not cur.fetchone():
                cur.execute(f"ALTER TABLE {ptbl} ADD COLUMN image_url TEXT DEFAULT ''")

        # --- Add photo_date column to all photo tables ---
        for ptbl in _photo_tables:
            cur.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_name = %s AND column_name = 'photo_date'",
                (ptbl,),
            )
            if not cur.fetchone():
                cur.execute(f"ALTER TABLE {ptbl} ADD COLUMN photo_date TEXT DEFAULT ''")

        if admin_row:
            admin_id = admin_row[0]
            for tbl in _tracking_tables:
                cur.execute(
                    f"UPDATE {tbl} SET created_by_user_id = %s WHERE created_by_user_id IS NULL",
                    (admin_id,),
                )

        # --- Reset all SERIAL/BIGSERIAL sequences to avoid PK conflicts ---
        _seq_resets = [
            ("dim_annotation",              "annotation_id"),
            ("dim_time",                     "time_id"),
            ("dim_city",                     "city_id"),
            ("dim_city_period_detail",       "period_detail_id"),
            ("dim_city_period_detail_item",  "period_detail_item_id"),
            ("fact_city_population",         "population_id"),
            ("dim_city_fiche",               "fiche_id"),
            ("dim_city_fiche_section",       "section_id"),
            ("dim_city_photo",               "photo_id"),
            ("dim_event",                    "event_id"),
            ("dim_event_location",           "event_location_id"),
            ("dim_event_photo",              "event_photo_id"),
            ("dim_person",                   "person_id"),
            ("dim_person_location",          "person_location_id"),
            ("dim_person_photo",             "person_photo_id"),
            ("dim_monument",                 "monument_id"),
            ("dim_monument_location",        "monument_location_id"),
            ("dim_monument_photo",           "monument_photo_id"),
            ("dim_legend",                   "legend_id"),
            ("dim_legend_location",          "legend_location_id"),
            ("dim_legend_photo",             "legend_photo_id"),
            ("dim_country",                  "country_id"),
            ("dim_country_photo",            "photo_id"),
            ("dim_region",                   "region_id"),
            ("dim_region_period_detail",     "region_period_id"),
            ("dim_region_period_detail_item","item_id"),
            ("dim_region_photo",             "photo_id"),
        ]
        for tbl, pk in _seq_resets:
            try:
                cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{tbl}', '{pk}'), "
                    f"COALESCE((SELECT MAX({pk}) FROM {tbl}), 0) + 1, false)"
                )
            except Exception:
                pass  # table may not exist yet

        # --- population source / validation columns ---
        _pop_source_columns = [
            ("dim_city", "population_validated", "BOOLEAN DEFAULT FALSE"),
            ("dim_city", "population_validated_at", "TIMESTAMPTZ"),
            ("dim_region", "population_validated", "BOOLEAN DEFAULT FALSE"),
            ("dim_region", "population_validated_at", "TIMESTAMPTZ"),
            ("dim_country", "population_validated", "BOOLEAN DEFAULT FALSE"),
            ("dim_country", "population_validated_at", "TIMESTAMPTZ"),
            ("fact_city_population", "source_url", "TEXT"),
            ("fact_city_population", "source_label", "TEXT"),
            ("fact_city_population", "validated_at", "TIMESTAMPTZ"),
            ("fact_region_population", "source_url", "TEXT"),
            ("fact_region_population", "source_label", "TEXT"),
            ("fact_region_population", "validated_at", "TIMESTAMPTZ"),
            ("fact_country_population", "source_url", "TEXT"),
            ("fact_country_population", "source_label", "TEXT"),
            ("fact_country_population", "validated_at", "TIMESTAMPTZ"),
        ]
        for tbl, col, col_type in _pop_source_columns:
            try:
                cur.execute(f"ALTER TABLE {tbl} ADD COLUMN IF NOT EXISTS {col} {col_type}")
            except Exception:
                pass

        for filename in ("translations.sql", "translation_jobs.sql"):
            cur.execute((Path(__file__).resolve().parents[1] / "sql" / filename).read_text(encoding="utf-8"))

        # --- Inventions (patented or habit-changing breakthroughs) ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_invention (
                invention_id BIGSERIAL PRIMARY KEY,
                invention_name TEXT NOT NULL,
                invention_slug TEXT NOT NULL UNIQUE,
                invention_date TEXT,
                invention_year INTEGER,
                period_label TEXT,
                inventor_text TEXT,
                invention_category TEXT NOT NULL DEFAULT 'autre',
                invention_level INTEGER NOT NULL DEFAULT 2 CHECK (invention_level IN (1, 2)),
                summary TEXT,
                description TEXT,
                how_it_works TEXT,
                impact_society TEXT,
                source_text TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_invention_patent (
                patent_id BIGSERIAL PRIMARY KEY,
                invention_id BIGINT NOT NULL REFERENCES dim_invention(invention_id) ON DELETE CASCADE,
                patent_number TEXT NOT NULL,
                patent_office TEXT,
                patent_date TEXT,
                patent_title TEXT,
                patent_url TEXT,
                notes TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_invention_location (
                invention_location_id BIGSERIAL PRIMARY KEY,
                invention_id BIGINT NOT NULL REFERENCES dim_invention(invention_id) ON DELETE CASCADE,
                city_id BIGINT REFERENCES dim_city(city_id) ON DELETE SET NULL,
                region TEXT,
                country TEXT,
                role TEXT NOT NULL DEFAULT 'primary'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_invention_photo (
                invention_photo_id BIGSERIAL PRIMARY KEY,
                invention_id BIGINT NOT NULL REFERENCES dim_invention(invention_id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                object_key TEXT,
                storage_provider TEXT,
                mime_type TEXT,
                file_size BIGINT,
                checksum_sha256 TEXT,
                caption TEXT,
                source_url TEXT,
                attribution TEXT,
                image_url TEXT,
                photo_date TEXT DEFAULT '',
                is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                photo_order INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE OR REPLACE VIEW vw_invention_summary AS
            SELECT
                i.invention_id,
                i.invention_name,
                i.invention_slug,
                i.invention_date,
                i.invention_year,
                i.period_label,
                i.inventor_text,
                i.invention_category,
                i.invention_level,
                i.summary,
                i.created_at,
                COUNT(DISTINCT ipat.patent_id) AS patent_count,
                COUNT(DISTINCT il.invention_location_id) AS location_count,
                COUNT(DISTINCT iph.invention_photo_id) AS photo_count,
                STRING_AGG(DISTINCT COALESCE(dc.city_name, il.region, il.country), ',') AS location_names
            FROM dim_invention i
            LEFT JOIN dim_invention_patent ipat ON ipat.invention_id = i.invention_id
            LEFT JOIN dim_invention_location il ON il.invention_id = i.invention_id
            LEFT JOIN dim_city dc ON dc.city_id = il.city_id
            LEFT JOIN dim_invention_photo iph ON iph.invention_id = i.invention_id
            GROUP BY i.invention_id
        """)

        # --- Créations (music, books, paintings, sculpture, film, albums, etc.) ---
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_creation (
                creation_id BIGSERIAL PRIMARY KEY,
                creation_name TEXT NOT NULL,
                creation_slug TEXT NOT NULL UNIQUE,
                creation_date TEXT,
                creation_year INTEGER,
                creation_end_year INTEGER,
                period_label TEXT,
                creator_text TEXT,
                creation_category TEXT NOT NULL DEFAULT 'autre',
                creation_subcategory TEXT NOT NULL DEFAULT 'autre',
                movement_style TEXT,
                medium_or_format TEXT,
                location_kept TEXT,
                tracklist_or_parts TEXT,
                parent_creation_id BIGINT REFERENCES dim_creation(creation_id) ON DELETE SET NULL,
                creation_level INTEGER NOT NULL DEFAULT 2 CHECK (creation_level IN (1, 2)),
                summary TEXT,
                description TEXT,
                history TEXT,
                significance TEXT,
                source_text TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                updated_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_creation_location (
                creation_location_id BIGSERIAL PRIMARY KEY,
                creation_id BIGINT NOT NULL REFERENCES dim_creation(creation_id) ON DELETE CASCADE,
                city_id BIGINT REFERENCES dim_city(city_id) ON DELETE SET NULL,
                region TEXT,
                country TEXT,
                role TEXT NOT NULL DEFAULT 'primary'
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_creation_photo (
                creation_photo_id BIGSERIAL PRIMARY KEY,
                creation_id BIGINT NOT NULL REFERENCES dim_creation(creation_id) ON DELETE CASCADE,
                filename TEXT NOT NULL,
                object_key TEXT,
                storage_provider TEXT,
                mime_type TEXT,
                file_size BIGINT,
                checksum_sha256 TEXT,
                caption TEXT,
                source_url TEXT,
                attribution TEXT,
                image_url TEXT,
                photo_date TEXT DEFAULT '',
                is_primary BOOLEAN NOT NULL DEFAULT FALSE,
                photo_order INTEGER NOT NULL DEFAULT 0,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS dim_creation_score (
                score_id BIGSERIAL PRIMARY KEY,
                creation_id BIGINT NOT NULL REFERENCES dim_creation(creation_id) ON DELETE CASCADE,
                score_title TEXT NOT NULL,
                score_source TEXT,
                score_url TEXT,
                pdf_filename TEXT,
                abc_notation TEXT,
                notes TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            )
        """)
        cur.execute("""
            CREATE OR REPLACE VIEW vw_creation_summary AS
            SELECT
                c.creation_id,
                c.creation_name,
                c.creation_slug,
                c.creation_date,
                c.creation_year,
                c.creation_end_year,
                c.period_label,
                c.creator_text,
                c.creation_category,
                c.creation_subcategory,
                c.movement_style,
                c.medium_or_format,
                c.location_kept,
                c.creation_level,
                c.summary,
                c.created_at,
                COUNT(DISTINCT cl.creation_location_id) AS location_count,
                COUNT(DISTINCT cp.creation_photo_id) AS photo_count,
                STRING_AGG(DISTINCT COALESCE(dc.city_name, cl.region, cl.country), ',') AS location_names
            FROM dim_creation c
            LEFT JOIN dim_creation_location cl ON cl.creation_id = c.creation_id
            LEFT JOIN dim_city dc ON dc.city_id = cl.city_id
            LEFT JOIN dim_creation_photo cp ON cp.creation_id = c.creation_id
            GROUP BY c.creation_id
        """)

        # --- Generic entity-to-entity relations (extensible across all entity types) ---
        _all_entity_types_sql = "('person', 'monument', 'city', 'region', 'country', 'event', 'legend', 'invention', 'creation')"
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS entity_relation (
                relation_id BIGSERIAL PRIMARY KEY,
                source_type TEXT NOT NULL CHECK (source_type IN {_all_entity_types_sql}),
                source_id BIGINT NOT NULL,
                target_type TEXT NOT NULL CHECK (target_type IN {_all_entity_types_sql}),
                target_id BIGINT NOT NULL,
                relation_type TEXT NOT NULL,
                role_detail TEXT,
                source TEXT NOT NULL DEFAULT 'manual' CHECK (source IN ('auto', 'manual')),
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                created_by_user_id BIGINT REFERENCES app_user(user_id) ON DELETE SET NULL,
                UNIQUE (source_type, source_id, target_type, target_id, relation_type)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_entity_relation_source ON entity_relation (source_type, source_id)")
        cur.execute("CREATE INDEX IF NOT EXISTS idx_entity_relation_target ON entity_relation (target_type, target_id)")
        cur.execute(f"""
            CREATE TABLE IF NOT EXISTS entity_suggestion (
                suggestion_id BIGSERIAL PRIMARY KEY,
                source_type TEXT NOT NULL CHECK (source_type IN {_all_entity_types_sql}),
                source_id BIGINT NOT NULL,
                target_type TEXT NOT NULL CHECK (target_type IN {_all_entity_types_sql}),
                name TEXT NOT NULL,
                name_norm TEXT NOT NULL,
                location TEXT,
                year_text TEXT,
                role_label TEXT,
                relation_type TEXT NOT NULL DEFAULT 'architect',
                description TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                UNIQUE (source_type, source_id, target_type, name_norm)
            )
        """)
        cur.execute("CREATE INDEX IF NOT EXISTS idx_entity_suggestion_source ON entity_suggestion (source_type, source_id, target_type)")

        # Upgrade CHECK constraints on existing entity_relation / entity_suggestion tables to allow invention & creation
        for _tbl in ("entity_relation", "entity_suggestion"):
            for _col in ("source_type", "target_type"):
                _cname = f"{_tbl}_{_col}_check"
                try:
                    cur.execute(f"ALTER TABLE {_tbl} DROP CONSTRAINT IF EXISTS {_cname}")
                    cur.execute(f"ALTER TABLE {_tbl} ADD CONSTRAINT {_cname} CHECK ({_col} IN {_all_entity_types_sql})")
                except Exception:
                    pass

        for _tbl, _pk in (
            ("entity_relation", "relation_id"),
            ("entity_suggestion", "suggestion_id"),
            ("dim_invention", "invention_id"),
            ("dim_invention_patent", "patent_id"),
            ("dim_invention_location", "invention_location_id"),
            ("dim_invention_photo", "invention_photo_id"),
            ("dim_creation", "creation_id"),
            ("dim_creation_location", "creation_location_id"),
            ("dim_creation_photo", "creation_photo_id"),
            ("dim_creation_score", "score_id"),
        ):
            try:
                cur.execute(
                    f"SELECT setval(pg_get_serial_sequence('{_tbl}', '{_pk}'), "
                    f"COALESCE((SELECT MAX({_pk}) FROM {_tbl}), 0) + 1, false)"
                )
            except Exception:
                pass

        conn.commit()

        # First automatic pass: link existing persons (architects/engineers/...) with existing monuments once
        cur.execute("SELECT 1 FROM entity_relation WHERE source_type = 'person' AND target_type = 'monument' LIMIT 1")
        if cur.fetchone() is None:
            try:
                from .services.relation_service import auto_link_person_monuments
                wrapper = PostgresConnectionWrapper(database_url)
                try:
                    auto_link_person_monuments(wrapper)
                finally:
                    wrapper.close()
            except Exception:
                pass

        # First automatic pass: link existing monuments with cities, regions, and countries once
        cur.execute("SELECT 1 FROM entity_relation WHERE source_type = 'monument' AND relation_type = 'located_in' LIMIT 1")
        if cur.fetchone() is None:
            try:
                from .services.relation_service import auto_link_monument_locations
                wrapper = PostgresConnectionWrapper(database_url)
                try:
                    auto_link_monument_locations(wrapper)
                finally:
                    wrapper.close()
            except Exception:
                pass
    finally:
        # Release the advisory lock before closing
        try:
            conn.cursor().execute("SELECT pg_advisory_unlock(42)")
            conn.commit()
        except Exception:
            pass
        conn.close()
