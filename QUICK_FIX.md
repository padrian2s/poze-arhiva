# Quick Fix: Remove Oversized Batches

If you already have batches with files larger than 600MB (like the 4.74GB batch), follow these steps:

## Step 1: Clean Oversized Batches
```bash
python3 batch_git_pusher.py /Volumes/poze --clean-oversized
```

This will:
- Find all batches exceeding 600MB
- Remove those batches from the database
- Unassign the files (they become unbatched again)

## Step 2: Recreate Batches
```bash
python3 batch_git_pusher.py /Volumes/poze --create-batches
```

This will:
- Take all unbatched files
- Create new batches under 600MB
- **Skip** files larger than 600MB (they won't be committed)

## Step 3: Check Status
```bash
python3 batch_git_pusher.py /Volumes/poze --status
```

You should now see:
- All batches are under 600MB
- Files larger than 600MB are listed as "unbatched" or shown as "skipped"

## Step 4: Resume Committing
```bash
python3 batch_git_pusher.py /Volumes/poze --commit-push
```

The script will automatically resume from where you left off (or start from batch #1 if no batches have been committed yet).

---

## One-Line Fix (All Steps Combined)
```bash
python3 batch_git_pusher.py /Volumes/poze --clean-oversized --create-batches --commit-push
```

This will:
1. Clean oversized batches
2. Recreate proper batches
3. Start committing (auto-resumes from last successful batch)
