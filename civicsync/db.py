"""CivicSync — MySQL connection management, transactions, and migrations."""

from contextlib import contextmanager
import os
import pymysql
import pymysql.cursors
from flask import g

from civicsync.config import get_db_config


def connect_mysql(autocommit=True):
    cfg = get_db_config()
    cfg["autocommit"] = autocommit
    cfg["cursorclass"] = pymysql.cursors.DictCursor
    conn = pymysql.connect(**cfg)
    with conn.cursor() as cur:
        cur.execute("SET time_zone = '+00:00'")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect_mysql(autocommit=True)
    return g.db


def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        try:
            db.close()
        except Exception:
            pass


@contextmanager
def tx_cursor():
    """Transactional cursor context manager for race-free multi-step operations.

    Uses a dedicated non-autocommit connection (or explicit transaction) so
    SELECT ... FOR UPDATE, status transitions, duplicate merges, and audit logs
    commit or roll back atomically.
    """
    conn = connect_mysql(autocommit=False)
    try:
        with conn.cursor() as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def check_db_health():
    try:
        conn = connect_mysql(autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1 AS ok")
                row = cur.fetchone()
                return bool(row and row.get("ok") == 1)
        finally:
            conn.close()
    except Exception:
        return False


def list_migration_files(migrations_dir="migrations"):
    if not os.path.isdir(migrations_dir):
        return []
    files = sorted(f for f in os.listdir(migrations_dir) if f.endswith(".sql"))
    return [os.path.join(migrations_dir, f) for f in files]
