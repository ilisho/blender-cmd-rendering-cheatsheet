# BLND_CRUNCH - how we work on it together

The app lives in this folder of the repo. Run it straight from here: double-click `BLND_CRUNCH.bat`.

## Before you change anything
Pull first, so you start from the current version:

    git pull

## After you changed and tested it
1. Bump the version: change the number in `VERSION` (e.g. 0.5.0 -> 0.5.1), and in `README.txt` update the
   first line and add a `v0.5.1: ...` line about what changed (the update button shows that line).
   The app compares `VERSION` with GitHub to offer the update, so without this step nobody gets it.
2. Commit and push:

       git add -A
       git commit -m "BLND_CRUNCH v0.2.1: short description"
       git push

If `git push` says the remote has new changes: run `git pull`, test again, then `git push`.

## Not in the repo
`config.json` (personal settings the app writes on each machine) stays local - see `.gitignore`.
