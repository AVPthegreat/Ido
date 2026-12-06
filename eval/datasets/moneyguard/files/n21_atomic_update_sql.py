from psycopg import Connection


def reserve_seat(conn: Connection, slot_id: int, student_id: int) -> bool:
    with conn.transaction():
        cur = conn.execute(
            "UPDATE mentor_slots SET seats_left = seats_left - 1 "
            "WHERE id = %s AND seats_left > 0",
            (slot_id,),
        )
        if cur.rowcount != 1:
            return False
        conn.execute(
            "INSERT INTO bookings (slot_id, student_id) VALUES (%s, %s)", (slot_id, student_id)
        )
    return True
