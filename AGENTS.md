# Contributing to LabBaton

- Keep personal settings in a private LABBATON_HOME outside every checkout. Never put real names, account or host identifiers, local paths, private research details or machine-specific defaults in code, comments, examples or commits.
- Keep the installed service independent of development. Run tests with a temporary home, synthetic data and mocked transports. Never contact an actual model, desktop session or remote worker to test a checkout.
- Preserve the offline demo, opt-in SSH, explicit reasoning choices, manifest checks, event delivery and recovery without duplicate jobs. Keep public tool schemas compatible or document changes with a migration path.
- Update both guides and AI_INSTALL.md for setup changes. Include regression tests and run the offline suite before publishing.
- Inspect staged content, filenames, commit messages, author and committer fields and all outgoing commits before any push. Keep private profiles, raw logs, backups, generated archives, fixed digests and verification reports out of the repository and release assets. Runtime integrity checks belong in the code.
