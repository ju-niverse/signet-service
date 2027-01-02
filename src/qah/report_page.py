"""The report as one page that opens from disk: no script, no outside file, and every text from a ticket escaped.

Signet stamp: design scope, spine Dashboard, visual inherited from the signet website's tokens.
"""

from __future__ import annotations

from html import escape
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from qah.report import Asked, Story

MARKS = {
    "signed": ("\u2713", "signed off"),
    "written": ("\u2713", "written"),
    "draft": ("\u25d0", "draft"),
    "todo": ("\u00b7", "not started"),
}
UP = "../../"  # from .qa-kb/reports/ to the project's top folder

STYLE = """
:root{color-scheme:light;--paper:oklch(98% .006 85);--paper-2:oklch(95.5% .008 85);--ink:oklch(19% .01 60);
--ink-2:oklch(33% .012 60);--muted:oklch(45% .012 60);--rule:oklch(86% .01 80);--accent:oklch(50% .12 70);
--accent-soft:oklch(92% .05 80);--ok:oklch(43% .11 150);--ok-soft:oklch(92% .05 150);--bad:oklch(47% .17 27);
--bad-soft:oklch(92% .04 25)}
@media (prefers-color-scheme:dark){:root{color-scheme:dark;--paper:oklch(17% .008 250);--paper-2:oklch(21% .009 250);
--ink:oklch(95% .005 250);--ink-2:oklch(83% .008 250);--muted:oklch(71% .01 250);--rule:oklch(31% .01 250);
--accent:oklch(82% .15 80);--accent-soft:oklch(29% .05 80);--ok:oklch(76% .15 150);--ok-soft:oklch(24.5% .03 150);
--bad:oklch(70% .17 25);--bad-soft:oklch(24.5% .035 25)}}
*{box-sizing:border-box}
body{margin:0;background:var(--paper);color:var(--ink);font:16px/1.5 "Host Grotesk",ui-sans-serif,system-ui,sans-serif}
main{width:min(96vw,max(75vw,1080px));margin-inline:auto;padding:40px 0 96px}
h1{font-size:1.953rem;font-weight:500;letter-spacing:-.02em;margin:0;text-wrap:balance}
h2{font-size:1.25rem;font-weight:500;margin:40px 0 12px}h3{font-size:1rem;margin:16px 0 4px}
p{margin:4px 0}.quiet{color:var(--muted);font-size:.875rem}
.totals{display:flex;flex-wrap:wrap;gap:12px 40px;margin:24px 0 0;padding:16px 0;border-block:1px solid var(--rule)}
.totals div{display:flex;flex-direction:column-reverse}.totals dt{color:var(--muted);font-size:.875rem}
.totals dd{margin:0;font-size:1.953rem;font-weight:500;line-height:1.2;font-variant-numeric:tabular-nums}
.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;font-size:.875rem}
th,td{text-align:left;vertical-align:top;padding:8px 12px 8px 0;border-bottom:1px solid var(--rule)}
th{color:var(--muted);font-weight:500}td.stage,th.stage{text-align:center;padding-inline:6px}
.key{white-space:nowrap;font-weight:600}.key a{color:inherit}
.mark{display:inline-block;min-width:26px;padding:1px 6px;border-radius:6px;color:var(--muted)}
.signed,.written{background:var(--ok-soft);color:var(--ok)}.draft{background:var(--accent-soft);color:var(--accent)}
.stopped{background:var(--bad-soft);color:var(--bad)}
.legend{display:flex;flex-wrap:wrap;gap:4px 16px;margin-top:8px}
details{border-bottom:1px solid var(--rule);padding:12px 0}summary{cursor:pointer;font-weight:600}
summary:focus-visible,a:focus-visible{outline:2px solid var(--accent);outline-offset:2px}
summary span{font-weight:400;color:var(--ink-2)}a{color:var(--accent)}
li{margin:4px 0;overflow-wrap:anywhere}td{overflow-wrap:break-word}ul,ol{margin:4px 0;padding-left:24px}
.message{white-space:pre-wrap;background:var(--paper-2);border-radius:10px;padding:16px;margin:8px 0;user-select:all;
font-size:.875rem;overflow-wrap:anywhere}
@media (max-width:640px){main{padding:24px 12px}.stage-name{position:absolute;clip-path:inset(50%);height:1px;width:1px;
overflow:hidden}}
@media print{body{background:#fff;color:#000}main{width:100%}}
"""


def _link(path: str, text: str) -> str:
    return f'<a href="{UP}{quote(path)}">{escape(text)}</a>'


def _totals(stories: list[Story]) -> str:
    numbers = [
        ("stories", len(stories)),
        ("need you", sum(bool(s.needs()) for s in stories)),
        ("stopped", sum(s.held is not None for s in stories)),
        ("blocking questions", sum(s.blocking for s in stories)),
        ("test cases", sum(s.cases for s in stories)),
        ("blanks to fill", sum(s.blanks for s in stories)),
    ]
    shown = (f"<div><dt>{name}</dt><dd>{value}</dd></div>" for name, value in numbers if value)
    return f'<dl class="totals">{"".join(shown)}</dl>'


def _cell(state: str) -> str:
    sign, meaning = MARKS[state]
    return f'<td class="stage"><span class="mark {state}" role="img" aria-label="{meaning}">{sign}</span></td>'


def _row(story: Story) -> str:
    needs = escape("; ".join(story.needs()) or "Nothing")
    flag = ' class="mark stopped"' if story.held else ""
    title = f'<br><span class="quiet">{escape(story.title)}</span>' if story.title else ""
    return (
        f'<tr><td><a class="key" href="#{escape(story.key)}">{escape(story.key)}</a>{title}</td>'
        f"<td><span{flag}>{needs}</span></td>{''.join(map(_cell, story.stages))}</tr>"
    )


def _overview(stories: list[Story], stages: list[str]) -> str:
    heads = "".join(
        f'<th class="stage" scope="col">{n}<br><span class="stage-name">{name}</span></th>'
        for n, name in enumerate(stages, 1)
    )
    heads = f'<th scope="col">Story</th><th scope="col">Needs you</th>{heads}'
    ordered = sorted(stories, key=lambda s: (s.held is None, -s.blocking, not s.needs()))
    legend = "".join(f'<span><span class="mark {k}">{sign}</span> {text}</span>' for k, (sign, text) in MARKS.items())
    return (
        f'<h2>Where each story stands</h2><div class="scroll"><table><thead><tr>{heads}'
        f"</tr></thead><tbody>{''.join(map(_row, ordered))}</tbody></table></div>"
        f'<p class="quiet legend">{legend}</p>'
    )


def _remarks(stories: list[Story]) -> str:
    items = "".join(f"<li><strong>{escape(s.key)}</strong> {escape(text)}</li>" for s in stories for text in s.notes)
    return f"<h2>Remarks</h2><ul>{items}</ul>" if items else ""


def _message(asked: list[tuple[Story, Asked]]) -> str:
    """Ready to paste: the blocking ones first, numbered, one line each."""
    ordered = sorted(asked, key=lambda pair: not pair[1].blocking)
    lines = [
        f"{n}. {story.key}: {one.text}{' (blocking)' if one.blocking else ''}"
        for n, (story, one) in enumerate(ordered, 1)
    ]
    return "Hi, we need your input on these before the test cases can be finished:\n\n" + "\n".join(lines)


def _questions(stories: list[Story]) -> str:
    people: dict[str, list[tuple[Story, Asked]]] = {}
    for story in stories:
        for one in {one.text: one for one in sorted(story.waiting, key=lambda a: a.blocking)}.values():
            people.setdefault(one.owner, []).append((story, one))
    if not people:
        return ""
    parts = [
        f"<h3>{escape(name or 'Nobody named yet: choose who to ask')}</h3>"
        f'<div class="message">{escape(_message(asked))}</div>'
        for name, asked in sorted(people.items())
    ]
    return (
        '<h2>Questions, one message per person</h2><p class="quiet">Nothing has been sent. Click a message to select '
        f"all of it, then copy.</p>{''.join(parts)}"
    )


def _deferrals(stories: list[Story]) -> str:
    items = "".join(
        f"<li><strong>{escape(s.key)}</strong> {escape(text)}</li>"
        for s in stories
        for text in dict.fromkeys(a.text for a in s.asked if a.deferred)
    )
    if not items:
        return ""
    return f'<h2>Deferred questions</h2><p class="quiet">You decided that these stay open for now.</p><ul>{items}</ul>'


def _detail(story: Story) -> str:
    points = "1 open point" if len(story.gaps) == 1 else f"{len(story.gaps)} open points"
    facts = f"{story.criteria} acceptance criteria, {points} found in stage 2, {story.cases} test cases"
    gaps = "".join(f"<tr>{''.join(f'<td>{escape(cell)}</td>' for cell in row)}</tr>" for row in story.gaps)
    files = ", ".join(_link(f"{story.folder}/{name}", name) for name in story.files) or "none yet"
    return (
        f'<details id="{escape(story.key)}"><summary>{escape(story.key)} <span>{escape(story.title)}</span></summary>'
        f'<p class="quiet">{facts}</p>'
        + (f"<h3>Stopped</h3><p>{escape(story.held)}</p>" if story.held else "")
        + (
            "<h3>Open points and discrepancies found in stage 2</h3>"
            '<div class="scroll"><table><thead><tr><th>Id</th><th>Concerns</th>'
            f"<th>Status</th><th>Evidence</th></tr></thead><tbody>{gaps}</tbody></table></div>"
            if gaps
            else ""
        )
        + f"<h3>Files</h3><p>{files}</p></details>"
    )


def render(title: str, stories: list[Story], stages: list[str], made: str) -> str:
    return (
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'none'; style-src 'unsafe-inline'\">"
        '<meta name="viewport" content="width=device-width,initial-scale=1">'
        f"<title>{escape(title)}</title><style>{STYLE}</style></head><body><main><header><h1>{escape(title)}</h1>"
        f'<p class="quiet">Made {escape(made)} from the files in this project. It stays on this computer.</p></header>'
        f"{_totals(stories)}{_overview(stories, stages)}{_remarks(stories)}{_questions(stories)}"
        f"{_deferrals(stories)}"
        f"<h2>Each story</h2>{''.join(map(_detail, stories))}</main></body></html>\n"
    )
