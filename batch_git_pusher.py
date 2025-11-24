#!/usr/bin/env python3
"""
Large File Repository Batch Git Pusher
Scans a directory, creates batches under 600MB, and commits/pushes to Git.
Supports resume capability and selective scanning.
"""

import os
import sqlite3
import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from typing import Optional, List, Tuple
from datetime import datetime
import time


class BatchGitPusher:
    def __init__(self, source_dir: str, db_path: str = "batch_tracker.db",
                 max_batch_size_mb: float = 600, target_repo_dir: Optional[str] = None,
                 max_file_size_mb: float = 100):
        """
        Initialize the batch pusher.

        Args:
            source_dir: Directory to scan for files
            db_path: SQLite database path
            max_batch_size_mb: Maximum batch size in MB (default 600MB)
            target_repo_dir: Target Git repository directory (defaults to source_dir)
            max_file_size_mb: Maximum individual file size in MB (default 100MB for GitHub)
        """
        self.source_dir = Path(source_dir).resolve()
        self.db_path = db_path
        self.max_batch_size = int(max_batch_size_mb * 1024 * 1024)  # Convert to bytes
        self.max_file_size = int(max_file_size_mb * 1024 * 1024)  # Convert to bytes
        self.target_repo_dir = Path(target_repo_dir).resolve() if target_repo_dir else self.source_dir

        if not self.source_dir.exists():
            raise ValueError(f"Source directory does not exist: {source_dir}")

        self.conn = None
        self._init_database()

    def _init_database(self):
        """Initialize SQLite database with schema."""
        self.conn = sqlite3.connect(self.db_path)
        self.conn.execute("PRAGMA journal_mode=WAL")  # Better concurrency
        cursor = self.conn.cursor()

        # Files table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS files (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL UNIQUE,
                relative_path TEXT NOT NULL,
                size_bytes INTEGER NOT NULL,
                batch_id INTEGER,
                scanned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (batch_id) REFERENCES batches(id)
            )
        """)

        # Batches table
        cursor.execute("""
            CREATE TABLE IF NOT EXISTS batches (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                total_size_bytes INTEGER NOT NULL,
                file_count INTEGER NOT NULL,
                status TEXT NOT NULL DEFAULT 'pending',
                commit_hash TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                committed_at TIMESTAMP,
                error_message TEXT,
                CHECK (status IN ('pending', 'committing', 'committed', 'pushed', 'failed'))
            )
        """)

        # Create indexes for performance
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_files_batch
            ON files(batch_id)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_files_size
            ON files(size_bytes)
        """)
        cursor.execute("""
            CREATE INDEX IF NOT EXISTS idx_batches_status
            ON batches(status)
        """)

        self.conn.commit()

    def scan_directory(self, force_rescan: bool = False):
        """
        Scan the source directory and store file information.

        Args:
            force_rescan: If True, clear existing scan data and rescan
        """
        if force_rescan:
            print("🔄 Force rescan enabled. Clearing existing file data...")
            self.conn.execute("DELETE FROM files")
            self.conn.commit()

        cursor = self.conn.cursor()
        cursor.execute("SELECT COUNT(*) FROM files")
        existing_count = cursor.fetchone()[0]

        if existing_count > 0 and not force_rescan:
            print(f"📊 Found {existing_count:,} files already scanned. Use --force-rescan to rescan.")
            return

        print(f"🔍 Scanning directory: {self.source_dir}")
        print(f"⚠️  This may take a while for large directories...")

        file_count = 0
        total_size = 0
        batch_size = 1000  # Insert in batches for performance
        batch_data = []

        try:
            for root, dirs, files in os.walk(self.source_dir):
                # Skip .git directories
                if '.git' in dirs:
                    dirs.remove('.git')

                root_path = Path(root)

                for filename in files:
                    file_path = root_path / filename

                    try:
                        # Get file stats
                        stat_info = file_path.stat()
                        size = stat_info.st_size
                        relative_path = file_path.relative_to(self.source_dir)

                        batch_data.append((
                            str(file_path),
                            str(relative_path),
                            size
                        ))

                        file_count += 1
                        total_size += size

                        # Insert in batches
                        if len(batch_data) >= batch_size:
                            cursor.executemany(
                                "INSERT OR IGNORE INTO files (file_path, relative_path, size_bytes) VALUES (?, ?, ?)",
                                batch_data
                            )
                            self.conn.commit()
                            batch_data.clear()
                            print(f"  📁 Scanned {file_count:,} files ({self._format_size(total_size)})...", end='\r')

                    except (OSError, PermissionError) as e:
                        print(f"⚠️  Skipping {file_path}: {e}", file=sys.stderr)
                        continue

            # Insert remaining files
            if batch_data:
                cursor.executemany(
                    "INSERT OR IGNORE INTO files (file_path, relative_path, size_bytes) VALUES (?, ?, ?)",
                    batch_data
                )
                self.conn.commit()

            print(f"\n✅ Scan complete: {file_count:,} files ({self._format_size(total_size)})")

        except KeyboardInterrupt:
            print("\n⚠️  Scan interrupted. Progress saved.")
            self.conn.commit()
            raise

    def create_batches(self):
        """Create batches from unbatched files, respecting size constraints."""
        cursor = self.conn.cursor()

        # Check for unbatched files
        cursor.execute("SELECT COUNT(*), SUM(size_bytes) FROM files WHERE batch_id IS NULL")
        unbatched_count, unbatched_size = cursor.fetchone()

        if unbatched_count == 0:
            print("✅ All files are already batched.")
            return

        print(f"📦 Creating batches from {unbatched_count:,} unbatched files ({self._format_size(unbatched_size or 0)})")
        print(f"   Max batch size: {self._format_size(self.max_batch_size)}")

        # Get unbatched files ordered by size (largest first for better packing)
        cursor.execute("""
            SELECT id, size_bytes, relative_path
            FROM files
            WHERE batch_id IS NULL
            ORDER BY size_bytes DESC
        """)

        current_batch_files = []
        current_batch_size = 0
        batches_created = 0
        skipped_files = []

        for file_id, size, rel_path in cursor.fetchall():
            # Skip files that exceed max file size (e.g., GitHub's 100MB limit)
            if size > self.max_file_size:
                skipped_files.append((file_id, rel_path, size, 'exceeds_max_file_size'))
                continue

            # Skip files that exceed max batch size
            if size > self.max_batch_size:
                skipped_files.append((file_id, rel_path, size, 'exceeds_max_batch_size'))
                continue

            # Check if adding this file would exceed batch size
            if current_batch_size + size > self.max_batch_size and current_batch_files:
                # Save current batch
                self._create_batch_record(current_batch_files, current_batch_size)
                batches_created += 1
                current_batch_files = []
                current_batch_size = 0

            # Add file to current batch
            current_batch_files.append(file_id)
            current_batch_size += size

        # Save final batch
        if current_batch_files:
            self._create_batch_record(current_batch_files, current_batch_size)
            batches_created += 1

        print(f"✅ Created {batches_created} batches")

        if skipped_files:
            total_skipped_size = sum(size for _, _, size, _ in skipped_files)
            file_size_skipped = [f for f in skipped_files if f[3] == 'exceeds_max_file_size']
            batch_size_skipped = [f for f in skipped_files if f[3] == 'exceeds_max_batch_size']

            if file_size_skipped:
                file_size_total = sum(size for _, _, size, _ in file_size_skipped)
                print(f"⚠️  Skipped {len(file_size_skipped):,} files (>{self._format_size(self.max_file_size)}, total: {self._format_size(file_size_total)})")
                if len(file_size_skipped) <= 10:
                    for _, rel_path, size, _ in file_size_skipped:
                        print(f"   - {rel_path} ({self._format_size(size)})")
                else:
                    for _, rel_path, size, _ in file_size_skipped[:5]:
                        print(f"   - {rel_path} ({self._format_size(size)})")
                    print(f"   ... and {len(file_size_skipped) - 5} more files")

            if batch_size_skipped:
                batch_size_total = sum(size for _, _, size, _ in batch_size_skipped)
                print(f"⚠️  Skipped {len(batch_size_skipped):,} files (exceeds batch size, total: {self._format_size(batch_size_total)})")

        self._print_batch_summary()

    def _create_batch_record(self, file_ids: List[int], total_size: int):
        """Create a batch record and assign files to it."""
        cursor = self.conn.cursor()

        # Create batch
        cursor.execute(
            "INSERT INTO batches (total_size_bytes, file_count, status) VALUES (?, ?, 'pending')",
            (total_size, len(file_ids))
        )
        batch_id = cursor.lastrowid

        # Assign files to batch
        cursor.executemany(
            "UPDATE files SET batch_id = ? WHERE id = ?",
            [(batch_id, fid) for fid in file_ids]
        )

        self.conn.commit()

    def commit_and_push_batches(self, start_from_batch: Optional[int] = None,
                                 push: bool = True, dry_run: bool = False):
        """
        Commit and optionally push pending batches.

        Args:
            start_from_batch: Start from specific batch ID (for resume). If None, automatically
                              resumes from the last successfully processed batch.
            push: Whether to push after commit
            dry_run: If True, show what would be done without doing it
        """
        cursor = self.conn.cursor()

        # If no start_from_batch specified, automatically determine where to resume
        if start_from_batch is None:
            cursor.execute("""
                SELECT MAX(id) FROM batches
                WHERE status IN ('committed', 'pushed')
            """)
            last_completed = cursor.fetchone()[0]

            if last_completed is not None:
                start_from_batch = last_completed + 1
                print(f"📍 Auto-resuming from batch #{start_from_batch} (last completed: #{last_completed})")

        # Find pending batches
        query = "SELECT id, total_size_bytes, file_count FROM batches WHERE status = 'pending'"
        if start_from_batch:
            query += f" AND id >= {start_from_batch}"
        query += " ORDER BY id"

        cursor.execute(query)
        pending_batches = cursor.fetchall()

        if not pending_batches:
            print("✅ No pending batches to commit.")
            return

        # Calculate totals for progress tracking
        total_batches = len(pending_batches)
        total_size = sum(size for _, size, _ in pending_batches)
        total_files = sum(file_count for _, _, file_count in pending_batches)

        print(f"🚀 Processing {total_batches} pending batches")
        print(f"   Total: {total_files:,} files ({self._format_size(total_size)})")
        if start_from_batch:
            print(f"   Range: Batch #{pending_batches[0][0]} to #{pending_batches[-1][0]}")

        # Track cumulative progress and timing
        processed_batches = 0
        processed_size = 0
        processed_files = 0
        start_time = time.time()
        batch_times = []  # Track individual batch times (without wait) for averaging
        ROLLING_WINDOW = 10  # Use last 10 batches for more accurate estimates

        for batch_id, size, file_count in pending_batches:
            batch_start_time = time.time()
            processed_batches += 1
            progress_pct = (processed_batches / total_batches) * 100

            print(f"\n{'[DRY RUN] ' if dry_run else ''}[{processed_batches}/{total_batches}] ({progress_pct:.0f}%) Batch #{batch_id}: {file_count} files ({self._format_size(size)})")

            try:
                if not dry_run:
                    self._update_batch_status(batch_id, 'committing')

                # Get files in this batch
                cursor.execute("""
                    SELECT file_path, relative_path
                    FROM files
                    WHERE batch_id = ?
                """, (batch_id,))
                batch_files = cursor.fetchall()

                if dry_run:
                    print(f"  Would commit {len(batch_files)} files")
                    for _, rel_path in batch_files[:5]:
                        print(f"    - {rel_path}")
                    if len(batch_files) > 5:
                        print(f"    ... and {len(batch_files) - 5} more files")
                    continue

                # Copy files to target repo if needed
                if self.target_repo_dir != self.source_dir:
                    self._copy_files_to_repo(batch_files)

                # Git add files
                self._git_add_files(batch_files)

                # Git commit
                commit_msg = f"Batch #{batch_id}: {file_count} files ({self._format_size(size)})\n\nAuto-generated by batch_git_pusher"
                commit_hash = self._git_commit(commit_msg)

                # Update batch record
                cursor.execute("""
                    UPDATE batches
                    SET status = 'committed', commit_hash = ?, committed_at = CURRENT_TIMESTAMP
                    WHERE id = ?
                """, (commit_hash, batch_id))
                self.conn.commit()

                print(f"  ✅ Committed: {commit_hash[:8]}")

                # Git push
                push_start_time = time.time()
                if push:
                    self._git_push()
                    push_elapsed = time.time() - push_start_time
                    cursor.execute(
                        "UPDATE batches SET status = 'pushed' WHERE id = ?",
                        (batch_id,)
                    )
                    self.conn.commit()
                    print(f"  ✅ Pushed to remote (took {self._format_time(push_elapsed)})")

                # Track batch time BEFORE the wait (actual processing time)
                batch_elapsed_before_wait = time.time() - batch_start_time
                batch_times.append(batch_elapsed_before_wait)

                # Update cumulative stats (needed for remaining_batches calculation)
                processed_size += size
                processed_files += file_count
                remaining_batches = total_batches - processed_batches
                remaining_size = total_size - processed_size
                remaining_files = total_files - processed_files

                # Calculate time estimates using rolling average of recent batches
                elapsed_total = time.time() - start_time
                if processed_batches > 0:
                    # Use rolling window average for more accurate recent estimates
                    recent_batches = batch_times[-ROLLING_WINDOW:] if len(batch_times) > ROLLING_WINDOW else batch_times
                    avg_batch_time = sum(recent_batches) / len(recent_batches)

                    # Add 20s per remaining batch (except the last one)
                    wait_time_per_batch = 20 if remaining_batches > 1 else 0
                    avg_time_per_batch = avg_batch_time + wait_time_per_batch

                    estimated_remaining_time = avg_time_per_batch * remaining_batches
                    estimated_total_time = elapsed_total + estimated_remaining_time

                    elapsed_str = self._format_time(elapsed_total)
                    remaining_str = self._format_time(estimated_remaining_time)
                    total_str = self._format_time(estimated_total_time)
                    batch_time_str = self._format_time(batch_elapsed_before_wait)

                    print(f"  📊 Progress: {self._format_size(processed_size)}/{self._format_size(total_size)} " +
                          f"({processed_files:,}/{total_files:,} files) | Remaining: {remaining_batches} batches")
                    print(f"  ⏱️  Batch: {batch_time_str} | Elapsed: {elapsed_str} | ETA: {remaining_str} | Total: {total_str}")
                else:
                    print(f"  📊 Progress: {self._format_size(processed_size)}/{self._format_size(total_size)} " +
                          f"({processed_files:,}/{total_files:,} files) | Remaining: {remaining_batches} batches")

                # Wait after showing stats (if push was enabled and there are remaining batches)
                if push and remaining_batches > 0:
                    print(f"  ⏸️  Waiting 20s to avoid rate limiting...")
                    time.sleep(20)

            except subprocess.CalledProcessError as e:
                error_msg = f"Git error: {e.stderr if hasattr(e, 'stderr') else str(e)}"
                print(f"  ❌ Error: {error_msg}", file=sys.stderr)

                if not dry_run:
                    cursor.execute(
                        "UPDATE batches SET status = 'failed', error_message = ? WHERE id = ?",
                        (error_msg, batch_id)
                    )
                    self.conn.commit()

                raise

            except Exception as e:
                error_msg = str(e)
                print(f"  ❌ Error: {error_msg}", file=sys.stderr)

                if not dry_run:
                    cursor.execute(
                        "UPDATE batches SET status = 'failed', error_message = ? WHERE id = ?",
                        (error_msg, batch_id)
                    )
                    self.conn.commit()

                raise

        # Print final summary
        if not dry_run and processed_batches > 0:
            total_elapsed = time.time() - start_time
            avg_time = sum(batch_times) / len(batch_times) if batch_times else 0

            print(f"\n{'='*60}")
            print(f"✅ BATCH PROCESSING COMPLETE")
            print(f"{'='*60}")
            print(f"Processed: {processed_batches} batches")
            print(f"Total data: {self._format_size(processed_size)}")
            print(f"Total files: {processed_files:,}")
            print(f"Total time: {self._format_time(total_elapsed)}")
            print(f"Avg time/batch: {self._format_time(avg_time)}")
            print(f"Status: {'Committed and Pushed' if push else 'Committed (not pushed)'}")
            print(f"{'='*60}")

    def _copy_files_to_repo(self, batch_files: List[Tuple[str, str]]):
        """Copy files from source to target repository."""
        for src_path, rel_path in batch_files:
            dest_path = self.target_repo_dir / rel_path
            dest_path.parent.mkdir(parents=True, exist_ok=True)

            # Use os.link for hardlink (efficient) or fall back to copy
            try:
                os.link(src_path, dest_path)
            except OSError:
                import shutil
                shutil.copy2(src_path, dest_path)

    def _git_add_files(self, batch_files: List[Tuple[str, str]]):
        """Add files to Git staging area."""
        file_paths = [rel_path for _, rel_path in batch_files]

        # Add files in chunks to avoid command line length limits
        chunk_size = 100
        for i in range(0, len(file_paths), chunk_size):
            chunk = file_paths[i:i + chunk_size]
            subprocess.run(
                ['git', 'add'] + chunk,
                cwd=self.target_repo_dir,
                check=True,
                capture_output=True,
                text=True
            )

    def _git_commit(self, message: str) -> str:
        """Create a Git commit and return the commit hash."""
        result = subprocess.run(
            ['git', 'commit', '-m', message],
            cwd=self.target_repo_dir,
            check=True,
            capture_output=True,
            text=True
        )

        # Get commit hash
        result = subprocess.run(
            ['git', 'rev-parse', 'HEAD'],
            cwd=self.target_repo_dir,
            check=True,
            capture_output=True,
            text=True
        )

        return result.stdout.strip()

    def _git_push(self):
        """Push commits to remote."""
        # First check if we have a remote configured
        result = subprocess.run(
            ['git', 'remote'],
            cwd=self.target_repo_dir,
            capture_output=True,
            text=True
        )

        if not result.stdout.strip():
            raise RuntimeError("No git remote configured. Please add a remote first: git remote add origin <url>")

        # Get current branch name
        result = subprocess.run(
            ['git', 'branch', '--show-current'],
            cwd=self.target_repo_dir,
            check=True,
            capture_output=True,
            text=True
        )
        current_branch = result.stdout.strip()

        # Check if branch has upstream
        result = subprocess.run(
            ['git', 'rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'],
            cwd=self.target_repo_dir,
            capture_output=True,
            text=True
        )

        # If no upstream, set it up automatically
        if result.returncode != 0:
            print(f"  ⚙️  Setting upstream for branch '{current_branch}'...")
            subprocess.run(
                ['git', 'push', '--set-upstream', 'origin', current_branch],
                cwd=self.target_repo_dir,
                check=True,
                capture_output=True,
                text=True
            )
        else:
            # Normal push
            subprocess.run(
                ['git', 'push'],
                cwd=self.target_repo_dir,
                check=True,
                capture_output=True,
                text=True
            )

    def _update_batch_status(self, batch_id: int, status: str):
        """Update batch status."""
        self.conn.execute(
            "UPDATE batches SET status = ? WHERE id = ?",
            (status, batch_id)
        )
        self.conn.commit()

    def _print_batch_summary(self):
        """Print summary of batches by status."""
        cursor = self.conn.cursor()
        cursor.execute("""
            SELECT status, COUNT(*), SUM(total_size_bytes), SUM(file_count)
            FROM batches
            GROUP BY status
        """)

        print("\n📊 Batch Summary:")
        for status, count, total_size, total_files in cursor.fetchall():
            print(f"   {status.upper()}: {count} batches, {total_files:,} files, {self._format_size(total_size or 0)}")

    def print_status(self):
        """Print overall status."""
        cursor = self.conn.cursor()

        # File stats
        cursor.execute("SELECT COUNT(*), SUM(size_bytes) FROM files")
        total_files, total_size = cursor.fetchone()

        cursor.execute("SELECT COUNT(*), SUM(size_bytes) FROM files WHERE batch_id IS NULL")
        unbatched_files, unbatched_size = cursor.fetchone()

        # Batch stats
        cursor.execute("SELECT COUNT(*) FROM batches")
        total_batches = cursor.fetchone()[0]

        print("\n" + "="*60)
        print("📊 STATUS SUMMARY")
        print("="*60)
        print(f"Files scanned:    {total_files:,} ({self._format_size(total_size or 0)})")
        print(f"Unbatched files:  {unbatched_files:,} ({self._format_size(unbatched_size or 0)})")
        print(f"Total batches:    {total_batches}")

        if total_batches > 0:
            self._print_batch_summary()

        print("="*60)

    def list_large_files(self, output_file: Optional[str] = None):
        """List all files exceeding max_file_size."""
        cursor = self.conn.cursor()

        cursor.execute("""
            SELECT relative_path, size_bytes
            FROM files
            WHERE size_bytes > ?
            ORDER BY size_bytes DESC
        """, (self.max_file_size,))

        large_files = cursor.fetchall()

        if not large_files:
            print(f"✅ No files exceed {self._format_size(self.max_file_size)}")
            return

        total_size = sum(size for _, size in large_files)

        print(f"\n{'='*80}")
        print(f"📋 FILES EXCEEDING {self._format_size(self.max_file_size)}")
        print(f"{'='*80}")
        print(f"Total: {len(large_files):,} files ({self._format_size(total_size)})")
        print(f"{'='*80}\n")

        # Display format
        output_lines = []
        for rel_path, size in large_files:
            line = f"{self._format_size(size):>12}  {rel_path}"
            output_lines.append(line)
            print(line)

        print(f"\n{'='*80}")
        print(f"Total: {len(large_files):,} files ({self._format_size(total_size)})")
        print(f"{'='*80}")

        # Write to file if requested
        if output_file:
            with open(output_file, 'w') as f:
                f.write(f"Files exceeding {self._format_size(self.max_file_size)}\n")
                f.write(f"Total: {len(large_files):,} files ({self._format_size(total_size)})\n")
                f.write("="*80 + "\n\n")
                for line in output_lines:
                    f.write(line + "\n")
                f.write("\n" + "="*80 + "\n")
                f.write(f"Total: {len(large_files):,} files ({self._format_size(total_size)})\n")
            print(f"\n💾 Written to: {output_file}")

    def reset_failed_batches(self):
        """Reset failed batches to pending status."""
        cursor = self.conn.cursor()
        cursor.execute("UPDATE batches SET status = 'pending', error_message = NULL WHERE status = 'failed'")
        affected = cursor.rowcount
        self.conn.commit()
        print(f"✅ Reset {affected} failed batches to pending status")

    def clean_oversized_batches(self):
        """Remove batches that exceed the max batch size and unassign their files."""
        cursor = self.conn.cursor()

        # Find oversized batches
        cursor.execute("""
            SELECT id, total_size_bytes, file_count
            FROM batches
            WHERE total_size_bytes > ?
        """, (self.max_batch_size,))

        oversized = cursor.fetchall()

        if not oversized:
            print("✅ No oversized batches found")
            return

        print(f"🧹 Found {len(oversized)} oversized batches")

        for batch_id, size, file_count in oversized:
            print(f"   Removing batch #{batch_id}: {file_count} files ({self._format_size(size)})")

            # Unassign files from this batch
            cursor.execute("UPDATE files SET batch_id = NULL WHERE batch_id = ?", (batch_id,))

            # Delete the batch
            cursor.execute("DELETE FROM batches WHERE id = ?", (batch_id,))

        self.conn.commit()
        print(f"✅ Cleaned {len(oversized)} oversized batches")
        print(f"💡 Run --create-batches to re-batch the unassigned files")

    def clean_batches_with_large_files(self, reset_git: bool = False):
        """Remove batches containing files that exceed max_file_size and unassign their files."""
        cursor = self.conn.cursor()

        # Find batches with files exceeding max file size
        cursor.execute("""
            SELECT DISTINCT b.id, b.total_size_bytes, b.file_count, b.status, b.commit_hash
            FROM batches b
            JOIN files f ON f.batch_id = b.id
            WHERE f.size_bytes > ?
            ORDER BY b.id
        """, (self.max_file_size,))

        problem_batches = cursor.fetchall()

        if not problem_batches:
            print("✅ No batches contain files exceeding max file size")
            return

        print(f"🧹 Found {len(problem_batches)} batches containing oversized files")

        # Check if any were already committed
        committed_batches = [b for b in problem_batches if b[3] in ('committed', 'pushed')]

        if committed_batches and reset_git:
            print(f"⚠️  {len(committed_batches)} batches were already committed to Git")
            print(f"🔄 Resetting Git to remove problematic commits...")

            # Find the earliest problematic batch ID
            earliest_bad_batch = min(b[0] for b in committed_batches)

            # Find the last good commit (batch before the earliest bad one)
            cursor.execute("""
                SELECT commit_hash FROM batches
                WHERE id < ? AND status IN ('committed', 'pushed') AND commit_hash IS NOT NULL
                ORDER BY id DESC
                LIMIT 1
            """, (earliest_bad_batch,))

            last_good = cursor.fetchone()

            if last_good:
                last_good_commit = last_good[0]
                print(f"   Resetting to commit: {last_good_commit[:8]} (before batch #{earliest_bad_batch})")

                # Reset git to last good commit
                subprocess.run(
                    ['git', 'reset', '--hard', last_good_commit],
                    cwd=self.target_repo_dir,
                    check=True,
                    capture_output=True,
                    text=True
                )
                print(f"   ✅ Git reset complete")
            else:
                print(f"   ⚠️  No good commit found before batch #{earliest_bad_batch}")
                print(f"   💡 You may need to manually reset: git reset --hard <commit>")

        for batch_id, size, file_count, status, commit_hash in problem_batches:
            # Get the oversized files in this batch
            cursor.execute("""
                SELECT relative_path, size_bytes
                FROM files
                WHERE batch_id = ? AND size_bytes > ?
            """, (batch_id, self.max_file_size))

            oversized_files = cursor.fetchall()

            print(f"   Batch #{batch_id} (status: {status}): {len(oversized_files)} oversized files")
            for rel_path, fsize in oversized_files[:3]:
                print(f"      - {rel_path} ({self._format_size(fsize)})")
            if len(oversized_files) > 3:
                print(f"      ... and {len(oversized_files) - 3} more")

            # Unassign ALL files from this batch
            cursor.execute("UPDATE files SET batch_id = NULL WHERE batch_id = ?", (batch_id,))

            # Delete the batch
            cursor.execute("DELETE FROM batches WHERE id = ?", (batch_id,))

        self.conn.commit()
        print(f"✅ Cleaned {len(problem_batches)} batches from database")
        print(f"💡 Run --create-batches to re-batch the files (oversized files will be skipped)")

    @staticmethod
    def _format_size(size_bytes: int) -> str:
        """Format bytes to human readable format."""
        for unit in ['B', 'KB', 'MB', 'GB', 'TB']:
            if size_bytes < 1024.0:
                return f"{size_bytes:.2f} {unit}"
            size_bytes /= 1024.0
        return f"{size_bytes:.2f} PB"

    @staticmethod
    def _format_time(seconds: float) -> str:
        """Format seconds to human readable format (days, hours, minutes, seconds)."""
        if seconds < 60:
            return f"{int(seconds)}s"

        minutes = int(seconds // 60)
        seconds = int(seconds % 60)

        if minutes < 60:
            return f"{minutes}m {seconds}s"

        hours = minutes // 60
        minutes = minutes % 60

        if hours < 24:
            return f"{hours}h {minutes}m {seconds}s"

        days = hours // 24
        hours = hours % 24

        return f"{days}d {hours}h {minutes}m {seconds}s"

    def close(self):
        """Close database connection."""
        if self.conn:
            self.conn.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def main():
    parser = argparse.ArgumentParser(
        description="Batch large file repositories into Git commits under size constraints",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Scan directory and create batches
  %(prog)s /path/to/large/folder --scan

  # Commit and push all pending batches (auto-resumes from last completed)
  %(prog)s /path/to/large/folder --commit-push

  # Full workflow: scan and commit
  %(prog)s /path/to/large/folder --scan --commit-push

  # Resume from specific batch (overrides auto-resume)
  %(prog)s /path/to/large/folder --commit-push --start-from 42

  # Dry run to see what would be committed
  %(prog)s /path/to/large/folder --commit-push --dry-run

  # Force rescan
  %(prog)s /path/to/large/folder --scan --force-rescan

  # Reset failed batches
  %(prog)s /path/to/large/folder --reset-failed

  # Clean oversized batches and re-create with new limits
  %(prog)s /path/to/large/folder --clean-oversized --create-batches

  # Set custom file size limit (e.g., 50MB instead of 100MB)
  %(prog)s /path/to/large/folder --max-file-size 50 --scan

  # List all files exceeding the file size limit
  %(prog)s /path/to/large/folder --list-large-files
  %(prog)s /path/to/large/folder --list-large-files --output large_files.txt
        """
    )

    parser.add_argument('source_dir', help='Source directory to scan')
    parser.add_argument('--db', default='batch_tracker.db', help='SQLite database path (default: batch_tracker.db)')
    parser.add_argument('--max-batch-size', type=float, default=600, help='Maximum batch size in MB (default: 600)')
    parser.add_argument('--max-file-size', type=float, default=100, help='Maximum individual file size in MB (default: 100 for GitHub)')
    parser.add_argument('--target-repo', help='Target Git repository directory (default: source_dir)')
    parser.add_argument('--output', help='Output file path for --list-large-files')

    # Actions
    parser.add_argument('--scan', action='store_true', help='Scan directory and store file information')
    parser.add_argument('--force-rescan', action='store_true', help='Force rescan even if files exist in DB')
    parser.add_argument('--create-batches', action='store_true', help='Create batches from unbatched files')
    parser.add_argument('--commit-push', action='store_true', help='Commit and push pending batches')
    parser.add_argument('--no-push', action='store_true', help='Commit but do not push')
    parser.add_argument('--start-from', type=int, help='Start from specific batch ID (default: auto-resume from last completed)')
    parser.add_argument('--dry-run', action='store_true', help='Show what would be done without doing it')
    parser.add_argument('--status', action='store_true', help='Print status summary')
    parser.add_argument('--reset-failed', action='store_true', help='Reset failed batches to pending')
    parser.add_argument('--clean-oversized', action='store_true', help='Remove batches exceeding max batch size')
    parser.add_argument('--clean-large-files', action='store_true', help='Remove batches containing files exceeding max file size')
    parser.add_argument('--reset-git', action='store_true', help='When cleaning large files, also reset Git to remove bad commits')
    parser.add_argument('--list-large-files', action='store_true', help='List all files exceeding max file size')

    args = parser.parse_args()

    # If no action specified, show status
    if not (args.scan or args.create_batches or args.commit_push or args.status or args.reset_failed or args.clean_oversized or args.clean_large_files or args.list_large_files):
        args.status = True

    try:
        with BatchGitPusher(
            args.source_dir,
            args.db,
            args.max_batch_size,
            args.target_repo,
            args.max_file_size
        ) as pusher:

            if args.scan:
                pusher.scan_directory(force_rescan=args.force_rescan)
                pusher.create_batches()

            if args.create_batches:
                pusher.create_batches()

            if args.clean_oversized:
                pusher.clean_oversized_batches()

            if args.clean_large_files:
                pusher.clean_batches_with_large_files(reset_git=args.reset_git)

            if args.reset_failed:
                pusher.reset_failed_batches()

            if args.list_large_files:
                pusher.list_large_files(output_file=args.output)

            if args.commit_push:
                pusher.commit_and_push_batches(
                    start_from_batch=args.start_from,
                    push=not args.no_push,
                    dry_run=args.dry_run
                )

            if args.status:
                pusher.print_status()

    except KeyboardInterrupt:
        print("\n⚠️  Interrupted by user")
        sys.exit(1)
    except Exception as e:
        print(f"❌ Error: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == '__main__':
    main()
