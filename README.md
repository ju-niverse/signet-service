# siignet

`qah`, the command-line client for the signet service. The service is by invitation: the operator adds your
GitHub account before you can sign in.

## Install

Needs macOS or Linux, Python 3.10 or later and [pipx](https://pipx.pypa.io). On Linux it also needs `secret-tool`
(Debian and Ubuntu: `apt install libsecret-tools`) and an unlocked keyring.

```sh
pipx install git+https://github.com/ju-niverse/signet-service
```

To read Word, PDF and PowerPoint attachments, install `"siignet[attachments] @ git+https://github.com/ju-niverse/signet-service"`
instead. Then add the skill to Claude Code:

```sh
claude plugin marketplace add ju-niverse/signet-service
claude plugin install siignet@siignet
```

## Use

In Claude Code, from the project's top folder, ask for QA on a ticket or run `/siignet:qa PROJ-123`. The skill works
through one step at a time and stops for your sign-off at the end of each of the first six stages. The next stage starts
only when you say so.

| Stage | What it does |
| --- | --- |
| 1. Spec ingest | Saves a word-for-word copy of the ticket in your project |
| 2. Knowledge base and claims | Lists what the ticket states and what it leaves open |
| 3. Clarification | Turns each open point into a cited answer, or a question for a named person |
| 4. Requirements | Brings everything signed off so far into one set of requirements |
| 5. Test cases | Scores the risks, then writes the test cases |
| 6. Execution | Runs the test cases on your computer, with your access, and saves the evidence |
| 7. Digest | Sorts the failures, drafts the bugs and writes the completion report. There is nothing to sign off |

The ticket is read from Jira by Claude Code, through its Atlassian connector, and a bug is filed there only after you confirm
that one. Without that connector you supply the ticket and file the bugs yourself. Browser tests use its Playwright plugin. The service has no connection to either.

The project needs a `.qa-kb/` folder with its settings. `qah init` creates it from four answers: a short product
name, the Jira project key, the project name and the Jira site. It never changes a `.qa-kb/` that is already there.

If Jira may not be connected, answer `none` for the site. You then supply each ticket yourself: Jira's XML or Word
export, a PDF or saved page, a text file, or pasted text. Every form but text needs the `attachments` install above.
Comments and attachments have to be supplied too, and a later change to the ticket is not noticed.

The same commands work by hand:

```sh
qah login --service https://signet.nauht.workers.dev
qah doctor                              # is everything working, and if not, what to run
qah init                                # set up the project in this folder, once
qah start PROJ-123                      # the first step for a ticket
qah next                                # the current step again, or where the run stands
qah epic start PROJ-10 --stories PROJ-1 PROJ-2   # stages 1 to 3 for several stories together
qah report PROJ-10                      # where they stand: a short table, and a page to open
qah check <name> <story-folder>         # send files to a check and print its result
qah check --list <name> <story-folder>  # show what would be sent, and send nothing
qah render workbook sprint.xlsx --sprint "Sprint 1" --story <story-folder> --write
qah logout
```

`qah render` also fills `signoff-rtm` and `velocity` in the same workbook. Without `--write` it only reports.
Run both commands from the project's top folder. Exit codes: 0 clean, 1 findings, 2 could not run.

To use the service from Claude Code as an MCP server:

```sh
claude mcp add --transport http signet https://signet.nauht.workers.dev/mcp
```

It has one tool so far, which shows the version of the service. The pipeline runs through `qah`.

The operator manages access with `qah admin users`, `qah admin allow <username>` and
`qah admin revoke <username>`.

## A whole epic

Ask Claude Code for QA on an epic. It lists the stories, you confirm them, and stages 1 and 2 run for all of them without
stopping. Then you get one table, and can answer "sign off all except PROJ-3". Each story still gets its own sign-off.
Stage 3 gathers the open questions of all the stories into one message per person. Requirements and test cases go one
story at a time, because each needs reading.

`qah report` writes a page to `.qa-kb/reports/` with every story, its stage, open points, questions and links to its
files. It is made on your computer from your files and is never sent.

## The write guard

While a run is under way in a project, the plugin checks each file Claude Code is about to write against the
project's own policy in `.qa-kb/gate.yaml`, and stops the write if the policy refuses it. A signed-off file can't be
edited, for example. If the service can't be reached, nothing under `.qa-kb/` is written; the rest of the project is
not held up. Only Claude Code's file tools are guarded, not shell commands. Runs are kept in `.qa-kb/.qa-runs/`, and
deleting that folder turns the guard off.

`qah gate <file>` asks the same question by hand.

## What it keeps

- Your session goes in the macOS Keychain or the Linux keyring, never in a file. Programs running as you may
  still be able to ask the keychain for it.
- `~/.config/qah/config.json` holds the service address and nothing else.
- Signing in shares your public GitHub profile with the service. It asks GitHub for no other access.
- The service keeps your GitHub user ID and username, the date you were added, and the records that keep you signed in. It
  keeps none of your project's files, and writes no logs of requests.

## What is sent

The service never connects to your Jira, and `qah` never asks for a Jira password or token. Checks do receive text from
your project, which can include the ticket. [SECURITY.md](SECURITY.md) has the full commitment.

**`qah init`** sends nothing about your project. It fetches blank settings files and fills in your answers here.

**`qah start`** and **`qah next`** send the step the run is at, and the name and sign-off status of each file in the
story folder. They never send what a file says. The run is kept in `.qa-kb/.qa-runs/` in your project.

**`qah check`** sends the text files you name, plus the settings and change requests in `.qa-kb/`. It also names
the paths those settings mention, so a check can tell whether they exist. The service runs the check in memory and
keeps none of it. When you name the whole project, `.gitignore`, the ESLint settings and
`.github/workflows/` go too.

**The write guard** sends the name of the file about to be written, and the project's settings and change requests.
For a file in `.qa-kb/` it sends the current text as well, because a signed-off file is recognised by its status line.

**`qah report`** and **`qah tool`** run on your computer and send nothing. The tools for a test run are among them: checking its evidence,
packing it for a reviewer, and reading the test runner's report.

**`qah render`** also sends the values in the workbook you name, as text. The `.xlsx` itself is read and written
only on your computer. It sends the *names* of evidence files in the story folder, never their content, because
a result has to point at evidence that exists.

`qah` never sends images, recordings, `evidence/` folders, Playwright's JSON reports, other hidden files, or files whose name suggests a
password, token or saved sign-in. The rule is `may_travel()` in [`src/qah/project.py`](src/qah/project.py). It
goes by name and type, not content, so keep secrets out of your notes and test cases.

## Develop

```sh
PYTHONPATH=src python3 -m unittest discover -s tests
QAH_REAL_KEYCHAIN=1 PYTHONPATH=src python3 -m unittest discover -s tests   # also uses your keychain
ruff check . && ruff format --check . && mypy
```

MIT licence.
