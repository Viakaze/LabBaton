# Contributing to LabBaton

Use a fresh virtual environment from the repository root.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install .
python -m unittest discover -s tests -v
labbaton demo
```

Unit tests use temporary workspaces and simulated transports. The Linux-only loopback test launches a local supervisor with a synthetic experiment and a fake GPU inventory. It needs no SSH account or CUDA device. CI exercises Python on macOS and Linux. It does not certify third-party service availability.

Keep changes focused. Include tests for failure and recovery as well as successful execution. Keep the two README files and guides aligned. Review staged files and author metadata before pushing. Use synthetic inputs, check [SECURITY.md](SECURITY.md), and never commit state or authentication material.
