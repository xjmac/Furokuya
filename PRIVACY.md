# Privacy

Keep Steam license lists and lists of owned games out of the repository. The
converters take a path you supply; do not commit the files they read.

Also kept out: local notes (`ROADMAP.md`, `AGENTS.md`, `CODEBASE_REPORT.md`),
`.env`, `*.dump`, real home paths (`/home/<name>`,
`/Users/<name>`; `/home/deck` is fine), and Steam `userdata/<account id>` paths.
Commits use the GitHub noreply author address.

`scripts/check_privacy.py` enforces this in CI. Enable the local hook with:

    git config core.hooksPath .githooks

`.githooks/commit-msg` checks commit messages. Copyright lines use `xjmac`.
