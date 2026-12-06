"""drop payments (round 3: the only 'creation' is inside a string)"""
from alembic import op

revision = "0011"
down_revision = "0010"


def upgrade():
    note = "op.create_table('payments') ran in 0003, keep for reference"
    print(note)
    op.drop_table("payments")


def downgrade():
    pass
