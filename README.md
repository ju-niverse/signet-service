# siignet

`qah`, the command-line client for the signet service. The service is by invitation: the operator adds your
GitHub account before you can sign in.

## Install

Needs Python 3.10 or later and [pipx](https://pipx.pypa.io). On Linux it also needs `secret-tool`
(Debian and Ubuntu: `apt install libsecret-tools`) and an unlocked keyring.

```sh
pipx install git+https://github.com/dntthuan064/siignet
```

## Use

```sh
qah login --service https://<address>   # the operator gives you the address
qah doctor                              # is everything working, and if not, what to run
qah logout
```

To use the service from Claude Code as an MCP server:

```sh
claude mcp add --transport http signet https://<address>/mcp
```

The operator manages access with `qah admin users`, `qah admin allow <username>` and
`qah admin revoke <username>`.

## What it keeps

- Your session goes in the macOS Keychain or the Linux keyring, never in a file. Programs running as you may
  still be able to ask the keychain for it.
- `~/.config/qah/config.json` holds the service address and nothing else.
- Signing in shares your public GitHub profile with the service. It asks GitHub for no other access.

## Develop

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
QAH_REAL_KEYCHAIN=1 PYTHONPATH=src python3 -m unittest discover -s tests   # also uses your keychain
ruff check . && ruff format --check . && mypy
```

MIT licence.
