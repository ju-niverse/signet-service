# Security

## What we commit to

1. **The service never connects to your Jira**, Confluence, repository, test environment or any other system of yours.
   The only outside address it can call is GitHub, to check who is signing in.
2. **`qah` never asks for a Jira password or token**, and there is nowhere to give it one. `qah` connects only to the
   service address you signed in to.
3. **Your files are not stored.** The service uses what `qah` sends in memory, answers, and keeps nothing. It logs nothing.
   What it does store is who may sign in: a GitHub username and id, and the sign-in sessions.
4. **`qah` sends no more than the README lists**, and shows it to you first if you ask.

## How a ticket is read

There are two ways, and the user picks.

**With Jira connected to Claude.** Claude reads the ticket on your computer, through the Atlassian connection you set up in Claude, with your own access.
Claude then saves it in your project's `.qa-kb/` folder. You make that connection with Atlassian and Anthropic, and their
terms cover what they receive. The service and `qah` take no part in it.

**With no Jira connection at all.** You export, save or paste the ticket, and `qah tool ticket-intake` reads it on your
computer. The copy it keeps, under `tickets/<KEY>/supplied/`, is never sent to the service. Claude still reads the text,
and the files written from it quote the ticket, so the next section applies to them.

## What the service does see

The commitments above are about access and storage. They don't mean the service never sees ticket text.

- **`qah check`, `qah render` and the write guard** send the full text of the files they work on. Files such as
  requirements and test cases quote the ticket.
- **Some checks take the whole `.qa-kb/` folder.** That includes the saved copy of each ticket and its comments,
  and the names and account ids of its assignee and reporter.
- **`qah start` and `qah next`** send file names and sign-off status, not what the files say.
- **`qah init`, `qah report` and `qah tool`** send nothing from your project.

To see what a check would send, without sending it: `qah check --list <name> <folder>`. If your company does not allow
ticket text to leave its systems, do not use the hosted service for that project.

## What you can check yourself

`qah` is open source. All its network code is in [`service.py`](src/qah/service.py), and a test fails if another file
gains any. What may be sent is decided in [`project.py`](src/qah/project.py).

The service's code is private, so commitments 1 and 3 rest on our word. Automated checks refuse a change that adds
another outside address, storage or logging.

## Reporting a problem

Use **Report a vulnerability** on the repository's Security tab if it is there. Otherwise open an issue that asks for a
private contact, and leave the details out.
