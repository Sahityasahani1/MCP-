"""Dual-Engine Database Manager (PostgreSQL + SQLite WAL via SQLAlchemy Core).

Manages persistent users, encrypted BYOK API credentials, multi-tenant isolated
chat/research session history, dataset artifact ownership, and pipeline jobs.
Uses PostgreSQL when DATABASE_URL is configured, or thread-safe SQLite WAL locally.
"""

import json
import os
import time
import uuid
from pathlib import Path
from typing import List, Dict, Any, Optional

import sqlalchemy as sa
from sqlalchemy import (
    MetaData,
    Table,
    Column,
    String,
    Integer,
    Float,
    Text,
    ForeignKey,
    Index,
    UniqueConstraint,
    event,
    func,
)

metadata = MetaData()

users_table = Table(
    "users",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("email", String(320), unique=True, nullable=False),
    Column("hashed_password", Text, nullable=True),
    Column("full_name", String(200), nullable=False),
    Column("avatar_url", Text, nullable=True),
    Column("provider", String(64), nullable=False, server_default="local"),
    Column("provider_id", String(255), nullable=True),
    Column("created_at", Float, nullable=False),
    Column("last_login", Float, nullable=False),
)
Index("idx_users_email", users_table.c.email)
Index("idx_users_provider", users_table.c.provider, users_table.c.provider_id)

sessions_table = Table(
    "sessions",
    metadata,
    Column("session_id", String(128), primary_key=True),
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("title", String(255), nullable=False),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)
Index("idx_sessions_user", sessions_table.c.user_id, sessions_table.c.updated_at.desc())

messages_table = Table(
    "messages",
    metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("session_id", String(128), ForeignKey("sessions.session_id", ondelete="CASCADE"), nullable=False),
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("role", String(32), nullable=False),
    Column("content", Text, nullable=False),
    Column("metadata_json", Text, nullable=True),
    Column("created_at", Float, nullable=False),
)
Index("idx_messages_session", messages_table.c.session_id, messages_table.c.created_at.asc())
Index("idx_messages_user", messages_table.c.user_id)

dataset_artifacts_table = Table(
    "dataset_artifacts",
    metadata,
    Column("artifact_id", String(64), primary_key=True),
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("filename", String(255), nullable=False),
    Column("format", String(32), nullable=False),
    Column("storage_key", Text, nullable=False),
    Column("dataset_id", String(255), nullable=True),
    Column("size_bytes", Integer, nullable=False, server_default="0"),
    Column("created_at", Float, nullable=False),
)
Index("idx_artifacts_user", dataset_artifacts_table.c.user_id, dataset_artifacts_table.c.created_at.desc())
Index("idx_artifacts_filename", dataset_artifacts_table.c.filename, dataset_artifacts_table.c.user_id)

pipeline_jobs_table = Table(
    "pipeline_jobs",
    metadata,
    Column("job_id", String(64), primary_key=True),
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("session_id", String(128), nullable=False),
    Column("dataset_id", String(255), nullable=False),
    Column("status", String(32), nullable=False, server_default="queued"),
    Column("error_message", Text, nullable=True),
    Column("result_json", Text, nullable=True),
    Column("created_at", Float, nullable=False),
    Column("updated_at", Float, nullable=False),
)
Index("idx_jobs_user_status", pipeline_jobs_table.c.user_id, pipeline_jobs_table.c.status)

user_credentials_table = Table(
    "user_credentials",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
    Column("provider", String(64), nullable=False),
    Column("encrypted_value", Text, nullable=False),
    Column("updated_at", Float, nullable=False),
    UniqueConstraint("user_id", "provider", name="uq_user_cred_provider"),
)
Index("idx_user_creds_uid", user_credentials_table.c.user_id)


class AMRADatabase:
    """Thread-safe multi-tenant database manager supporting PostgreSQL and SQLite WAL."""

    def __init__(self, db_path: Optional[str | Path] = None, database_url: Optional[str] = None):
        env_url = (database_url if database_url is not None else os.getenv("DATABASE_URL", "")).strip()
        if env_url and env_url.startswith(("postgresql://", "postgres://", "postgresql+")):
            # Normalize heroku/neon postgres:// prefix to postgresql+psycopg2://
            if env_url.startswith("postgres://"):
                env_url = "postgresql+psycopg2://" + env_url[len("postgres://"):]
            elif env_url.startswith("postgresql://"):
                env_url = "postgresql+psycopg2://" + env_url[len("postgresql://"):]
            self.backend = "postgresql"
            self.db_path = None
            self.engine = sa.create_engine(env_url, pool_pre_ping=True, pool_size=10, max_overflow=20)
        else:
            if db_path is None:
                storage_dir = Path(__file__).resolve().parent.parent.parent.parent / "data" / "sessions"
                storage_dir.mkdir(parents=True, exist_ok=True)
                self.db_path = storage_dir / "amra_users.db"
            else:
                self.db_path = Path(db_path)
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.backend = "sqlite_wal"
            self.engine = sa.create_engine(
                f"sqlite:///{self.db_path}",
                connect_args={"check_same_thread": False, "timeout": 15.0},
                pool_pre_ping=True,
            )

            @event.listens_for(self.engine, "connect")
            def _set_sqlite_pragmas(dbapi_conn, _connection_record):
                cur = dbapi_conn.cursor()
                cur.execute("PRAGMA journal_mode=WAL;")
                cur.execute("PRAGMA synchronous=NORMAL;")
                cur.execute("PRAGMA foreign_keys=ON;")
                cur.close()

        self._init_db()

    def get_backend_name(self) -> str:
        return self.backend

    def _init_db(self) -> None:
        """Creates schema tables and seeds default developer user if absent."""
        metadata.create_all(self.engine)
        with self.engine.begin() as conn:
            existing = conn.execute(
                sa.select(users_table.c.id).where(users_table.c.email == "developer@amra.local")
            ).first()
            if not existing:
                now = time.time()
                conn.execute(
                    users_table.insert().values(
                        id="usr_default_dev",
                        email="developer@amra.local",
                        hashed_password=None,
                        full_name="AMRA Research Developer",
                        avatar_url="https://api.dicebear.com/7.x/bottts/svg?seed=amra_dev",
                        provider="system",
                        provider_id=None,
                        created_at=now,
                        last_login=now,
                    )
                )

    @staticmethod
    def _row_dict(row) -> Optional[Dict[str, Any]]:
        return dict(row._mapping) if row is not None else None

    # =========================================================================
    # USER OPERATIONS
    # =========================================================================

    def create_user(
        self,
        email: str,
        hashed_password: Optional[str],
        full_name: str,
        avatar_url: Optional[str] = None,
        provider: str = "local",
        provider_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Creates a new user record."""
        user_id = f"usr_{uuid.uuid4().hex[:12]}"
        now = time.time()
        clean_email = email.strip().lower()
        avatar = avatar_url or f"https://api.dicebear.com/7.x/identicon/svg?seed={clean_email}"

        with self.engine.begin() as conn:
            conn.execute(
                users_table.insert().values(
                    id=user_id,
                    email=clean_email,
                    hashed_password=hashed_password,
                    full_name=full_name.strip(),
                    avatar_url=avatar,
                    provider=provider,
                    provider_id=provider_id,
                    created_at=now,
                    last_login=now,
                )
            )
        return self.get_user_by_id(user_id)  # type: ignore

    def get_user_by_email(self, email: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(users_table).where(users_table.c.email == email.strip().lower())
            ).first()
            return self._row_dict(row)

    def get_user_by_id(self, user_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(users_table).where(users_table.c.id == user_id)
            ).first()
            return self._row_dict(row)

    def get_user_by_provider(self, provider: str, provider_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(users_table).where(
                    sa.and_(
                        users_table.c.provider == provider.lower(),
                        users_table.c.provider_id == str(provider_id),
                    )
                )
            ).first()
            return self._row_dict(row)

    def update_last_login(self, user_id: str) -> None:
        with self.engine.begin() as conn:
            conn.execute(
                users_table.update()
                .where(users_table.c.id == user_id)
                .values(last_login=time.time())
            )

    def upsert_oauth_user(
        self,
        email: str,
        full_name: str,
        avatar_url: Optional[str],
        provider: str,
        provider_id: str,
    ) -> Dict[str, Any]:
        """Finds or creates a user authenticated via Google, GitHub, or Microsoft OAuth."""
        clean_email = email.strip().lower()
        existing = self.get_user_by_provider(provider, provider_id) or self.get_user_by_email(clean_email)
        now = time.time()

        if existing:
            user_id = existing["id"]
            updates: Dict[str, Any] = {
                "full_name": full_name,
                "last_login": now,
                "provider": provider,
                "provider_id": str(provider_id),
            }
            if avatar_url:
                updates["avatar_url"] = avatar_url
            with self.engine.begin() as conn:
                conn.execute(
                    users_table.update().where(users_table.c.id == user_id).values(**updates)
                )
            return self.get_user_by_id(user_id)  # type: ignore

        return self.create_user(
            email=clean_email,
            hashed_password=None,
            full_name=full_name,
            avatar_url=avatar_url,
            provider=provider,
            provider_id=str(provider_id),
        )

    # =========================================================================
    # SESSION & THREAD OPERATIONS
    # =========================================================================

    def create_or_update_session(self, session_id: str, user_id: str, title: Optional[str] = None) -> Dict[str, Any]:
        now = time.time()
        with self.engine.begin() as conn:
            row = conn.execute(
                sa.select(sessions_table).where(sessions_table.c.session_id == session_id)
            ).first()
            if row:
                vals: Dict[str, Any] = {"updated_at": now}
                if title:
                    vals["title"] = title
                conn.execute(
                    sessions_table.update()
                    .where(sessions_table.c.session_id == session_id)
                    .values(**vals)
                )
            else:
                conn.execute(
                    sessions_table.insert().values(
                        session_id=session_id,
                        user_id=user_id,
                        title=title or "New Research Thread",
                        created_at=now,
                        updated_at=now,
                    )
                )
        return self.get_session_by_id(session_id)  # type: ignore

    def get_session_by_id(self, session_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(sessions_table).where(sessions_table.c.session_id == session_id)
            ).first()
            return self._row_dict(row)

    def list_user_sessions(self, user_id: str, limit: int = 30) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            stmt = (
                sa.select(
                    sessions_table.c.session_id,
                    sessions_table.c.title,
                    sessions_table.c.created_at,
                    sessions_table.c.updated_at.label("last_updated"),
                    func.count(messages_table.c.id).label("message_count"),
                )
                .select_from(
                    sessions_table.outerjoin(
                        messages_table,
                        messages_table.c.session_id == sessions_table.c.session_id,
                    )
                )
                .where(sessions_table.c.user_id == user_id)
                .group_by(
                    sessions_table.c.session_id,
                    sessions_table.c.title,
                    sessions_table.c.created_at,
                    sessions_table.c.updated_at,
                )
                .order_by(sessions_table.c.updated_at.desc())
                .limit(limit)
            )
            return [dict(r._mapping) for r in conn.execute(stmt).fetchall()]

    def delete_user_session(self, session_id: str, user_id: str) -> bool:
        with self.engine.begin() as conn:
            res = conn.execute(
                sessions_table.delete().where(
                    sa.and_(
                        sessions_table.c.session_id == session_id,
                        sessions_table.c.user_id == user_id,
                    )
                )
            )
            return (res.rowcount or 0) > 0

    # =========================================================================
    # MESSAGE OPERATIONS
    # =========================================================================

    def add_message(
        self,
        session_id: str,
        user_id: str,
        role: str,
        content: str,
        metadata: Optional[Dict[str, Any]] = None,
    ) -> None:
        now = time.time()
        meta_str = json.dumps(metadata) if metadata else None
        self.create_or_update_session(session_id=session_id, user_id=user_id)

        with self.engine.begin() as conn:
            conn.execute(
                messages_table.insert().values(
                    session_id=session_id,
                    user_id=user_id,
                    role=role,
                    content=content,
                    metadata_json=meta_str,
                    created_at=now,
                )
            )
            if role == "user":
                sess_row = conn.execute(
                    sa.select(sessions_table.c.title).where(sessions_table.c.session_id == session_id)
                ).first()
                if sess_row and sess_row._mapping["title"] in ("New Research Thread", "Research Thread"):
                    snippet = content.strip()[:60]
                    if len(content.strip()) > 60:
                        snippet += "..."
                    conn.execute(
                        sessions_table.update()
                        .where(sessions_table.c.session_id == session_id)
                        .values(title=snippet, updated_at=now)
                    )

    def get_session_messages(
        self,
        session_id: str,
        user_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            if user_id:
                stmt = (
                    sa.select(
                        messages_table.c.role,
                        messages_table.c.content,
                        messages_table.c.metadata_json,
                        messages_table.c.created_at,
                    )
                    .select_from(
                        messages_table.join(
                            sessions_table,
                            sessions_table.c.session_id == messages_table.c.session_id,
                        )
                    )
                    .where(
                        sa.and_(
                            messages_table.c.session_id == session_id,
                            sessions_table.c.user_id == user_id,
                        )
                    )
                    .order_by(messages_table.c.id.asc())
                    .limit(limit)
                )
            else:
                stmt = (
                    sa.select(
                        messages_table.c.role,
                        messages_table.c.content,
                        messages_table.c.metadata_json,
                        messages_table.c.created_at,
                    )
                    .where(messages_table.c.session_id == session_id)
                    .order_by(messages_table.c.id.asc())
                    .limit(limit)
                )

            messages = []
            for row in conn.execute(stmt).fetchall():
                m = row._mapping
                meta = json.loads(m["metadata_json"]) if m["metadata_json"] else {}
                messages.append({
                    "role": m["role"],
                    "content": m["content"],
                    "metadata": meta,
                    "created_at": m["created_at"],
                })
            return messages

    # =========================================================================
    # TENANT ARTIFACT OWNERSHIP & PIPELINE JOB TRACKING
    # =========================================================================

    def register_artifact(
        self,
        user_id: str,
        filename: str,
        fmt: str,
        storage_key: str,
        size_bytes: int = 0,
        dataset_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        artifact_id = f"art_{uuid.uuid4().hex[:12]}"
        now = time.time()
        with self.engine.begin() as conn:
            conn.execute(
                dataset_artifacts_table.insert().values(
                    artifact_id=artifact_id,
                    user_id=user_id,
                    filename=filename,
                    format=fmt.upper(),
                    storage_key=storage_key,
                    dataset_id=dataset_id,
                    size_bytes=size_bytes,
                    created_at=now,
                )
            )
        return {
            "artifact_id": artifact_id,
            "user_id": user_id,
            "filename": filename,
            "format": fmt.upper(),
            "storage_key": storage_key,
            "dataset_id": dataset_id,
            "size_bytes": size_bytes,
            "created_at": now,
        }

    def list_user_artifacts(self, user_id: str, limit: int = 100) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            stmt = (
                sa.select(dataset_artifacts_table)
                .where(
                    sa.and_(
                        dataset_artifacts_table.c.user_id == user_id,
                        dataset_artifacts_table.c.storage_key.like("processed/%"),
                    )
                )
                .order_by(dataset_artifacts_table.c.created_at.desc())
                .limit(limit)
            )
            return [dict(r._mapping) for r in conn.execute(stmt).fetchall()]

    def get_user_artifact_by_filename(self, user_id: str, filename: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(dataset_artifacts_table)
                .where(
                    sa.and_(
                        dataset_artifacts_table.c.user_id == user_id,
                        dataset_artifacts_table.c.filename == filename,
                    )
                )
                .order_by(dataset_artifacts_table.c.created_at.desc())
                .limit(1)
            ).first()
            return self._row_dict(row)

    def delete_user_artifact(self, user_id: str, filename: str) -> bool:
        with self.engine.begin() as conn:
            res = conn.execute(
                dataset_artifacts_table.delete().where(
                    sa.and_(
                        dataset_artifacts_table.c.user_id == user_id,
                        dataset_artifacts_table.c.filename == filename,
                    )
                )
            )
            return (res.rowcount or 0) > 0

    def create_pipeline_job(self, job_id: str, user_id: str, session_id: str, dataset_id: str) -> Dict[str, Any]:
        now = time.time()
        with self.engine.begin() as conn:
            conn.execute(
                pipeline_jobs_table.insert().values(
                    job_id=job_id,
                    user_id=user_id,
                    session_id=session_id,
                    dataset_id=dataset_id,
                    status="queued",
                    created_at=now,
                    updated_at=now,
                )
            )
        return {"job_id": job_id, "user_id": user_id, "session_id": session_id, "dataset_id": dataset_id, "status": "queued"}

    def update_pipeline_job(
        self,
        job_id: str,
        status: str,
        result: Optional[Dict[str, Any]] = None,
        error_message: Optional[str] = None,
    ) -> None:
        now = time.time()
        vals: Dict[str, Any] = {"status": status, "updated_at": now}
        if result is not None:
            vals["result_json"] = json.dumps(result)
        if error_message is not None:
            vals["error_message"] = error_message
        with self.engine.begin() as conn:
            conn.execute(
                pipeline_jobs_table.update()
                .where(pipeline_jobs_table.c.job_id == job_id)
                .values(**vals)
            )

    def get_pipeline_job(self, job_id: str) -> Optional[Dict[str, Any]]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(pipeline_jobs_table).where(pipeline_jobs_table.c.job_id == job_id)
            ).first()
            return self._row_dict(row)

    def count_active_user_jobs(self, user_id: str) -> int:
        with self.engine.connect() as conn:
            count = conn.execute(
                sa.select(func.count())
                .select_from(pipeline_jobs_table)
                .where(
                    sa.and_(
                        pipeline_jobs_table.c.user_id == user_id,
                        pipeline_jobs_table.c.status.in_(["queued", "running"]),
                        pipeline_jobs_table.c.updated_at > time.time() - 300.0,
                    )
                )
            ).scalar()
            return int(count or 0)

    # =========================================================================
    # ENCRYPTED BYOK USER CREDENTIALS
    # =========================================================================

    def upsert_user_credential(self, user_id: str, provider: str, encrypted_value: str) -> None:
        clean_prov = provider.strip().lower()
        now = time.time()
        with self.engine.begin() as conn:
            existing = conn.execute(
                sa.select(user_credentials_table.c.id).where(
                    sa.and_(
                        user_credentials_table.c.user_id == user_id,
                        user_credentials_table.c.provider == clean_prov,
                    )
                )
            ).first()
            if existing:
                conn.execute(
                    user_credentials_table.update()
                    .where(user_credentials_table.c.id == existing._mapping["id"])
                    .values(encrypted_value=encrypted_value, updated_at=now)
                )
            else:
                conn.execute(
                    user_credentials_table.insert().values(
                        id=f"cred_{uuid.uuid4().hex[:12]}",
                        user_id=user_id,
                        provider=clean_prov,
                        encrypted_value=encrypted_value,
                        updated_at=now,
                    )
                )

    def list_user_credentials(self, user_id: str) -> List[Dict[str, Any]]:
        with self.engine.connect() as conn:
            rows = conn.execute(
                sa.select(user_credentials_table.c.provider, user_credentials_table.c.updated_at)
                .where(user_credentials_table.c.user_id == user_id)
            ).fetchall()
            return [{"provider": r._mapping["provider"], "configured": True, "updated_at": r._mapping["updated_at"]} for r in rows]

    def get_user_credential(self, user_id: str, provider: str) -> Optional[str]:
        with self.engine.connect() as conn:
            row = conn.execute(
                sa.select(user_credentials_table.c.encrypted_value).where(
                    sa.and_(
                        user_credentials_table.c.user_id == user_id,
                        user_credentials_table.c.provider == provider.strip().lower(),
                    )
                )
            ).first()
            return row._mapping["encrypted_value"] if row else None

    def delete_user_credential(self, user_id: str, provider: str) -> bool:
        with self.engine.begin() as conn:
            res = conn.execute(
                user_credentials_table.delete().where(
                    sa.and_(
                        user_credentials_table.c.user_id == user_id,
                        user_credentials_table.c.provider == provider.strip().lower(),
                    )
                )
            )
            return (res.rowcount or 0) > 0

    def ping(self) -> bool:
        try:
            with self.engine.connect() as conn:
                conn.execute(sa.text("SELECT 1")).fetchone()
                return True
        except Exception:
            return False


# Global Singleton Instance
amra_db = AMRADatabase()
