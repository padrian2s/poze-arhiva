# Batch Git Pusher

A Python script to handle large file repositories (1TB+) by intelligently batching files under GitHub's size constraints (600MB) and committing them in chunks.

## Features

- **Efficient Scanning**: Scans millions of files and stores metadata in SQLite
- **Smart Batching**: Creates batches under 600MB (configurable)
- **Resume Capability**: Can resume from any batch if interrupted
- **Separate Scan/Commit**: Scan once, commit multiple times
- **Retry Logic**: Reset failed batches and retry
- **Progress Tracking**: Full status reporting and batch tracking
- **Performance Optimized**: Uses WAL mode, batch inserts, and efficient file operations

## Requirements

- Python 3.7+
- Git repository initialized
- SQLite3 (included in Python standard library)

## Installation

```bash
# Make the script executable
chmod +x batch_git_pusher.py

# Or use python directly
python3 batch_git_pusher.py --help
```

## Usage

### Quick Start

```bash
# 1. Scan directory and create batches (one-time operation)
python3 batch_git_pusher.py /path/to/large/folder --scan

# 2. Commit and push all batches
python3 batch_git_pusher.py /path/to/large/folder --commit-push

# Or do both in one command
python3 batch_git_pusher.py /path/to/large/folder --scan --commit-push
```

### Common Workflows

#### Initial Setup (Scan Only)
```bash
# Scan the directory and create batches
python3 batch_git_pusher.py /path/to/1TB/folder --scan
```

#### Commit from Existing Scan
```bash
# Commit and push all pending batches
python3 batch_git_pusher.py /path/to/1TB/folder --commit-push

# Commit without pushing (push manually later)
python3 batch_git_pusher.py /path/to/1TB/folder --commit-push --no-push
```

#### Resume After Interruption
```bash
# Resume from batch #42
python3 batch_git_pusher.py /path/to/1TB/folder --commit-push --start-from 42
```

#### Clean Oversized Batches
```bash
# Remove batches with files larger than 600MB
python3 batch_git_pusher.py /path/to/1TB/folder --clean-oversized

# Then recreate batches (files > 600MB will be skipped)
python3 batch_git_pusher.py /path/to/1TB/folder --create-batches
```

#### Retry Failed Batches
```bash
# Reset failed batches to pending
python3 batch_git_pusher.py /path/to/1TB/folder --reset-failed

# Then commit again
python3 batch_git_pusher.py /path/to/1TB/folder --commit-push
```

#### Force Rescan
```bash
# Rescan directory (clears previous scan data)
python3 batch_git_pusher.py /path/to/1TB/folder --scan --force-rescan
```

#### Check Status
```bash
# View current status
python3 batch_git_pusher.py /path/to/1TB/folder --status
```

#### Dry Run
```bash
# See what would be committed without actually committing
python3 batch_git_pusher.py /path/to/1TB/folder --commit-push --dry-run
```

### Advanced Options

```bash
# Custom database location
python3 batch_git_pusher.py /source/folder --db /path/to/custom.db --scan

# Custom batch size (e.g., 500MB instead of 600MB)
python3 batch_git_pusher.py /source/folder --max-batch-size 500 --scan

# Scan from one location, commit to another repo
python3 batch_git_pusher.py /source/folder --target-repo /git/repo --scan --commit-push
```

## How It Works

### 1. Scanning Phase
- Walks through the directory tree recursively
- Stores file path, relative path, and size in SQLite database
- Skips `.git` directories automatically
- Handles permission errors gracefully
- Can be interrupted and resumed

### 2. Batch Creation
- Groups files into batches under 600MB (or custom size)
- Uses largest-first packing algorithm for efficient space usage
- **Skips files larger than batch size** (they won't be committed)
- Creates batch records in database

### 3. Commit Phase
- Processes batches sequentially
- Adds files to Git staging area
- Creates commits with descriptive messages
- Optionally pushes to remote
- Tracks commit hashes and status
- Can resume from any batch

### Database Schema

The script uses SQLite with two main tables:

#### Files Table
- `id`: Unique identifier
- `file_path`: Absolute file path
- `relative_path`: Path relative to source directory
- `size_bytes`: File size in bytes
- `batch_id`: Associated batch (NULL if unbatched)
- `scanned_at`: Timestamp of scan

#### Batches Table
- `id`: Unique identifier
- `total_size_bytes`: Total size of batch
- `file_count`: Number of files in batch
- `status`: pending, committing, committed, pushed, or failed
- `commit_hash`: Git commit hash (after commit)
- `created_at`: Batch creation timestamp
- `committed_at`: Commit timestamp
- `error_message`: Error details if failed

## Batch Status Flow

```
pending → committing → committed → pushed
                ↓
              failed (can be reset to pending)
```

## Status Output Example

```
============================================================
📊 STATUS SUMMARY
============================================================
Files scanned:    2,450,123 (987.45 GB)
Unbatched files:  0 (0.00 B)
Total batches:    1,685

📊 Batch Summary:
   PENDING: 850 batches, 1,225,061 files, 493.72 GB
   COMMITTED: 500 batches, 900,000 files, 350.50 GB
   PUSHED: 335 batches, 325,062 files, 143.23 GB
============================================================
```

## Error Handling

- **Permission Errors**: Skipped automatically during scan
- **Git Errors**: Batch marked as failed, can be reset and retried
- **Interrupted Operations**: Progress saved, can resume from last successful batch
- **Large Files**: Files exceeding batch size (>600MB) are skipped and not committed

## Performance Tips

1. **Separate Scan and Commit**: Scan once, commit later
2. **Use SSD**: Store database on SSD for faster operations
3. **Network Issues**: Use `--no-push` and push manually later
4. **Resume Capability**: Always use `--start-from` after interruption
5. **Batch Size**: Adjust with `--max-batch-size` based on your network

## Troubleshooting

### "No pending batches to commit"
```bash
# Create batches from scanned files
python3 batch_git_pusher.py /path/to/folder --create-batches
```

### Git push fails repeatedly
```bash
# Commit without pushing
python3 batch_git_pusher.py /path/to/folder --commit-push --no-push

# Then push manually in the target repo
cd /path/to/target/repo
git push
```

### Need to restart from scratch
```bash
# Force rescan
python3 batch_git_pusher.py /path/to/folder --scan --force-rescan

# Or delete database and start over
rm batch_tracker.db
python3 batch_git_pusher.py /path/to/folder --scan
```

### Check for failed batches
```bash
# View status
python3 batch_git_pusher.py /path/to/folder --status

# Reset failed batches
python3 batch_git_pusher.py /path/to/folder --reset-failed

# Retry
python3 batch_git_pusher.py /path/to/folder --commit-push
```

## Example: Complete Workflow

```bash
# Step 1: Initial scan (may take hours for 1TB)
python3 batch_git_pusher.py /mnt/large_data --scan
# Output: ✅ Scan complete: 2,450,123 files (987.45 GB)
#         ✅ Created 1,685 batches

# Step 2: Check status
python3 batch_git_pusher.py /mnt/large_data --status
# Shows: 1,685 pending batches

# Step 3: Start committing (can be interrupted anytime)
python3 batch_git_pusher.py /mnt/large_data --commit-push
# Processing Batch #1: 1,500 files (599.98 MB)
#   ✅ Committed: a1b2c3d4
#   ✅ Pushed to remote
# ... continues for all batches

# Step 4: If interrupted at batch #850
python3 batch_git_pusher.py /mnt/large_data --commit-push --start-from 850
# Resumes from batch #850

# Step 5: If some batches failed
python3 batch_git_pusher.py /mnt/large_data --reset-failed
python3 batch_git_pusher.py /mnt/large_data --commit-push
```

## Notes

- The script automatically skips `.git` directories
- Commit messages include batch number and size information
- Database uses WAL mode for better concurrency
- Files are added to Git in chunks to avoid command line length limits
- Batch size is enforced in bytes (600MB = 629,145,600 bytes)

## License

MIT License - Feel free to use and modify as needed.
