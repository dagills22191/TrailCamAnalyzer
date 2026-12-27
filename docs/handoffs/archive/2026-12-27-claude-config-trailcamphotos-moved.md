# Test photo folder moved handoff

**Origin repo:** claude-config
**Date:** 2026-12-27
**For:** TrailCamAnalyzer's session
**Status:** DONE 2026-12-27 @0083aa9: path updated in both memory files and local test scripts; 1,500 sampled files all matched their saved IDs. Not done: no full re-run from F:. Machine details trimmed, public repo.

`E:\TrailCamPhotos` is now `F:\TrailCamPhotos`. Tim asked for the move to free space on E:. The E: folder is gone.

- **Checked:** 33,635 files on both sides, every file's SHA1 matched before the originals were removed. Folder layout and modified times were copied unchanged.
- **Saved IDs:** `results.db` keys look like content hashes (64 hex characters), so a re-run should still be quick. Inferred from the table, not tested.
- **Speed:** F: is a SATA SSD, slower than E:. Don't compare run times with the 2 h 18 min run from E:.

**What's left for you:** update the path in your `project_v15_test_set.md` memory, its `MEMORY.md` line, and any local script that uses the old path. A search of the repo's `.py`, `.md` and `.json` files found none.
