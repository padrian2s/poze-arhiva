#!/usr/bin/env python3
"""Delete all records from batch_tracker.db that contain .Spotlight-V100 in their paths."""

import sqlite3
import sys
from pathlib import Path


def cleanup_spotlight(db_path: str = "batch_tracker.db", dry_run: bool = False):
    """Delete files with .Spotlight-V100 in their path."""
    db_file = Path(db_path)
    if not db_file.exists():
        print(f"Error: Database '{db_path}' not found")
        sys.exit(1)

    conn = sqlite3.connect(db_path)
    cursor = conn.cursor()

    # Count records to delete
    cursor.execute("""
        SELECT COUNT(*) FROM files
        WHERE file_path LIKE '%.Spotlight-V100%'
           OR relative_path LIKE '%.Spotlight-V100%'
    """)
    count = cursor.fetchone()[0]
    print(f"Found {count} records with .Spotlight-V100")

    if count == 0:
        print("Nothing to delete")
        conn.close()
        return

    if dry_run:
        print("Dry run - no changes made")
        # Show sample of what would be deleted
        cursor.execute("""
            SELECT id, relative_path FROM files
            WHERE file_path LIKE '%.Spotlight-V100%'
               OR relative_path LIKE '%.Spotlight-V100%'
            LIMIT 10
        """)
        print("\nSample records that would be deleted:")
        for row in cursor.fetchall():
            print(f"  ID {row[0]}: {row[1]}")
        conn.close()
        return

    # Delete the records
    cursor.execute("""
        DELETE FROM files
        WHERE file_path LIKE '%.Spotlight-V100%'
           OR relative_path LIKE '%.Spotlight-V100%'
    """)
    deleted = cursor.rowcount
    conn.commit()
    print(f"Deleted {deleted} records")

    # Vacuum to reclaim space
    print("Vacuuming database...")
    conn.execute("VACUUM")
    conn.close()
    print("Done")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="Delete .Spotlight-V100 records from batch_tracker.db")
    parser.add_argument("--db", default="batch_tracker.db", help="Path to database file")
    parser.add_argument("--dry-run", action="store_true", help="Show what would be deleted without deleting")
    args = parser.parse_args()

    cleanup_spotlight(args.db, args.dry_run)
