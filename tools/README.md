# tools

Repository helpers. They use only the Python standard library at runtime.

| File | Purpose |
|---|---|
| `run_tests.py` | Creates `<package>/.venv`, installs `requirements-dev.txt`, runs `pytest` for each package in `packages.txt`, then runs the comment check. Packages without a `tests/` folder are reported as skipped. |
| `check_no_comments.py` | Fails when a tracked or untracked non-ignored file has a comment or docstring. Allowed: shebang on line 1, `# syntax=`, `# noqa`, `# type:`, `// eslint-`, `// @ts-`. Without arguments it scans the repository; with paths it scans those files. |
| `packages.txt` | Ordered list of test packages. |

## Tests

Linux: `python3.12 tools/run_tests.py tools`

Windows: `py -3.12 tools\run_tests.py tools`
