# Contributing

Thank you for looking at the code. Two things to know first.

**Where a change goes.** `community/` is developed in the open: the Python package around the app, the Windows layer, the
desktop app, the runtime build. `bizbuilder/` is the same code HyperC runs for its hosted members, copied here with every
release. A pull request that changes `bizbuilder/` cannot be merged here, because the next release would overwrite it. Open an
issue, or show the change as a pull request and say so: when we take it, we carry it over, and it comes back with a release.

**Each release is one commit.** The history of the hosted app is not public. `SOURCE.json` names the internal commits a
release was made from. `bizbuilder/` comes without its comments and without its own tests: they are internal documents. The program code
is not changed by this; a few examples in the robots' texts are. If you wonder why something is as it is, open an issue and ask.

## How to work

[community/README.md](community/README.md) says how to run from source, test and build.

- Keep to the style around you: plain modules, small functions, a comment only where the code cannot say why.
- Words a member reads are short and plain. They say what happened and what to do.
- Test real behaviour. Never let a test touch `~/.hyperc-business`: set `HCB_HOME` and `HCB_WORKDIR` (the test set-up does).
- `community/` never edits `bizbuilder/`; it wraps the app at the places listed in `community/hcb_community/seams.py`.
- A new dependency needs a reason in the pull request and an entry in the lock files.
- No secrets, no private addresses, no names of real businesses or people. A check of every pull request looks for the
  first two (`python community/release/leaks.py`), and runs the tests. Run
  `npm --prefix community/desktop run smoke` yourself when you change the window.

By sending a contribution you agree that it is licensed under the Apache License 2.0, as the rest is (section 5 of the LICENSE).
