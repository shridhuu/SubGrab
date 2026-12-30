# Contributing to SubGrab

Keep runtime logic and regression tests in `SubGrab.py`. Keep site-specific discovery and track parsing separate from shared conversion and output code within the script.

1. Reproduce the problem with the smallest possible example. Use invented dialogue and identifiers.
2. Add a regression case inside `self_test()`. Mock network requests so tests run offline.
3. Run `python SubGrab.py --self-test` and `ruff check --isolated --select F,E9 SubGrab.py`.
4. Describe any CLI changes, update the README and mention the operating systems you tested.

For bug reports, include the SubGrab version, operating system, source type, command with placeholders and expected versus observed output. Remove credentials, signed links, account details and private file paths. Do not attach full subtitles, fonts, cookies, history databases or recordings of protected content.

Contributions are licensed under GPL-3.0-only.
