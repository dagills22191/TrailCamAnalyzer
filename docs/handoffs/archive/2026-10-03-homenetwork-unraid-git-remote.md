Origin: HomeNetwork, 2026-10-03.

# This repo now has an on-LAN git remote: `unraid`

**Status:** DONE 2026-12-26 @423d36e: caught unraid up to master 423d36e and v1.4.2, refs verified matching; push-after-commit adopted as a private memory; not done: no CLAUDE.md line, because this repo has none and is public

(Scrubbed before committing: this repo is public. Network and backup details removed.)

HomeNetwork created a private bare copy of this repo, added it as the remote `unraid`, and pushed all branches and tags.

**The ask:** the copy is only as fresh as the last push, so push there after each commit: `git push unraid master`. Off the home network that push fails, which is expected.
