import sqlite3


def find_user(conn: sqlite3.Connection, name: str) -> list[tuple]:
    cur = conn.cursor()
    cur.execute("SELECT id, email FROM users WHERE name = ?", (name,))
    return cur.fetchall()


def total(values: list[int]) -> int:
    return sum(values)
