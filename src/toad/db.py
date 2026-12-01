from datetime import datetime, timezone
import json
from typing import cast, TypedDict
from toad import paths
from toad.session_tracker import DEFAULT_TITLE

import aiosqlite

from textual import log


class Session(TypedDict):
    """Agent session fields."""

    id: int
    """Primary key."""
    agent: str
    """Title of the agent."""
    agent_identity: str
    """Agent identity."""
    agent_session_id: str
    """Agent's session id."""
    title: str
    """Title of session."""
    protocol: str
    """Protocol used."""
    promot_count: int
    """Number of prompts sent."""
    created_at: str
    """Time session was created."""
    last_used: str
    """Time sesison was last used."""
    meta_json: str
    """Text field containing JSON meta."""


class DB:
    """Toads database, for anything that isn't strictly configuration."""

    def __init__(self):
        self.path = paths.get_state() / "toad.db"

    def open(self) -> aiosqlite.Connection:
        return aiosqlite.connect(self.path)

    async def create(self) -> bool:
        """Create the tables if requried."""
        try:
            async with self.open() as db:
                await db.execute(
                    """
                    CREATE TABLE IF NOT EXISTS sessions (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        agent TEXT NOT NULL,
                        agent_identity TEXT NOT NULL,
                        agent_session_id TEXT NOT NULL,                                
                        title TEXT NOT NULL,      
                        protocol TEXT NOT NULL, 
                        prompt_count INTEGER DEFAULT 0,                
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        last_used TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        meta_json TEXT DEFAULT '{}'
                    )
                    """
                )
        except aiosqlite.Error:
            return False
        return True

    async def session_new(
        self,
        title: str,
        agent: str,
        agent_identity: str,
        agent_session_id: str,
        protocol: str = "acp",
        meta: dict[str, object] | None = None,
    ) -> int | None:
        meta_json = json.dumps(meta or {})
        try:
            async with self.open() as db:
                cursor = await db.execute(
                    """
                    INSERT INTO sessions (title, agent, agent_identity, agent_session_id, protocol, meta_json) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (
                        title,
                        agent,
                        agent_identity,
                        agent_session_id,
                        protocol,
                        meta_json,
                    ),
                )
                await db.commit()
                return cursor.lastrowid
        except aiosqlite.Error:
            return None

    async def session_update_last_used(self, id: int) -> bool:
        """Update the last used timestamp.

        Args:
            id: Session ID.

        Returns:
            Boolenan that indicates success.
        """
        now_utc = datetime.now(timezone.utc)
        try:
            async with self.open() as db:
                await db.execute(
                    "UPDATE sessions SET last_used = ? WHERE id = ?",
                    (
                        now_utc.isoformat(),
                        id,
                    ),
                )
                await db.commit()
        except aiosqlite.Error:
            return False
        return True

    async def session_update_title(
        self, id: int, title: str, *, from_user: bool
    ) -> bool:
        """Update the title. A title from the user is kept over those of the agent.

        Args:
            id: Session ID.
            title: New title.
            from_user: Is the title from the user?

        Returns:
            `True` if the title was updated, or `False` if the user named the session
                or there was an error.
        """
        meta = "coalesce(nullif(meta_json, ''), '{}')"
        # Titles of the agent were not stored before they were marked,
        # so any other unmarked title is from the user
        title_from = f"""
            coalesce(
                json_extract({meta}, '$.title_from'),
                CASE title WHEN ? THEN 'agent' ELSE 'user' END
            )
        """
        try:
            async with self.open() as db:
                cursor = await db.execute(
                    f"""
                    UPDATE sessions
                    SET title = ?, meta_json = json_set({meta}, '$.title_from', ?)
                    WHERE id = ? AND (? OR {title_from} = 'agent')
                    """,
                    (
                        title,
                        "user" if from_user else "agent",
                        id,
                        from_user,
                        DEFAULT_TITLE,
                    ),
                )
                await db.commit()
                return cursor.rowcount > 0
        except aiosqlite.Error as error:
            log.error(f"session_update_title failed: {error!r}")
            return False

    async def session_get(self, id: int) -> Session | None:
        """Get a sesison from its ID (PK).

        Args:
            session_id: The ID field (PK, not the agent_session_id)

        Returns:
            A Session if one is found, or `None`.
        """
        try:
            async with self.open() as db:
                db.row_factory = aiosqlite.Row
                cursor = await db.execute("SELECT * from sessions WHERE id = ?", (id,))
                row = await cursor.fetchone()
        except aiosqlite.Error:
            return None
        if row is None:
            return None
        session = cast(Session, dict(row))
        return session

    async def session_get_recent(self, max_results: int = 100) -> list[Session] | None:
        """Get the most recent sessions."""
        try:
            async with self.open() as db:
                db.row_factory = aiosqlite.Row
                cursor = await db.execute(
                    """SELECT * from sessions
                    ORDER BY last_used DESC
                    LIMIT ?""",
                    (max_results,),
                )
                rows = await cursor.fetchall()
        except aiosqlite.Error:
            return None
        sessions = [cast(Session, dict(row)) for row in rows]
        return sessions
