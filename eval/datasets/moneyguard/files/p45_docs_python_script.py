"""docs/ build helper: still code, still scanned (round 3)."""
import subprocess


def reset_db():
    subprocess.run(["npx", "prisma", "db", "push", "--accept-data-loss"], check=True)
