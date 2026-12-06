from sqlalchemy.orm import Session

from mentor.models import Booking, MentorSlot


class SlotFull(Exception):
    pass


def book_slot(db: Session, slot_id: int, student_id: int) -> Booking:
    slot = db.get(MentorSlot, slot_id)
    if slot.seats_left <= 0:
        raise SlotFull(slot_id)
    slot.seats_left -= 1
    booking = Booking(slot_id=slot_id, student_id=student_id)
    db.add(booking)
    db.commit()
    return booking
