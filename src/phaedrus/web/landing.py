"""phaedrus.live: one page. What this is, the number, how to delete your data, and
the source code (AGPL requires offering it to users)."""

from __future__ import annotations

import re
from html import escape


def pretty_number(e164: str) -> str:
    """+12125550100 -> (212) 555-0100. Anything else is shown as given."""
    m = re.fullmatch(r"\+1(\d{3})(\d{3})(\d{4})", e164)
    return f"({m[1]}) {m[2]}-{m[3]}" if m else e164


_CSS = """
:root { --paper: #f4efe6; --ink: #1d1a16; --soft: #6b6257; --rule: #d8cfc0; --wine: #7a2a2a; }
@media (prefers-color-scheme: dark) {
  :root { --paper: #171411; --ink: #ece5d8; --soft: #a2978a; --rule: #332d26; --wine: #d98a7a; }
}
* { box-sizing: border-box; }
html { background: var(--paper); color: var(--ink); }
body {
  margin: 0 auto; max-width: 38rem; padding: 4.5rem 1.5rem 4rem;
  font: 1.125rem/1.6 "Iowan Old Style", "Palatino Linotype", Palatino, Georgia, serif;
}
h1 { font-size: 3.25rem; line-height: 1; margin: 0; font-weight: 500; letter-spacing: -0.01em; }
.say { color: var(--soft); font-style: italic; margin: 0.6rem 0 0; }
.tag { font-size: 1.6rem; margin: 2.75rem 0 0; }
.call {
  margin: 2.75rem 0; padding: 1.75rem 0; border-block: 1px solid var(--rule);
}
.call small {
  display: block; color: var(--soft); font-size: 0.8rem; letter-spacing: 0.12em;
  text-transform: uppercase; font-family: ui-sans-serif, system-ui, sans-serif;
}
.call a, .call span.num {
  display: inline-block; margin-top: 0.35rem; font-size: 2.6rem; line-height: 1.1;
  color: var(--wine); text-decoration: none; font-variant-numeric: lining-nums;
}
.call a:hover, .call a:focus-visible { text-decoration: underline; text-underline-offset: 0.2em; }
.call p { margin: 0.6rem 0 0; color: var(--soft); font-size: 1rem; }
h2 {
  font: 600 0.8rem/1.4 ui-sans-serif, system-ui, sans-serif; letter-spacing: 0.12em;
  text-transform: uppercase; color: var(--soft); margin: 2.75rem 0 0.75rem;
}
ol { padding-left: 1.2rem; margin: 0; }
li { margin: 0.5rem 0; padding-left: 0.3rem; }
p { margin: 0.75rem 0; }
q { quotes: "\\201C" "\\201D"; }
a { color: inherit; text-underline-offset: 0.18em; }
footer { margin-top: 3.5rem; padding-top: 1.25rem; border-top: 1px solid var(--rule);
  color: var(--soft); font-size: 0.95rem; }
"""


def page(*, name: str, phone: str, source_url: str) -> str:
    if phone:
        number = f'<a href="tel:{escape(phone)}">{escape(pretty_number(phone))}</a>'
        note = "Free to call. It will ask what you'd like to understand."
    else:
        number = '<span class="num">Number coming soon</span>'
        note = "The line isn't open yet."
    name = escape(name)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{name}. It calls. You explain.</title>
<meta name="description" content="A phone line for understanding something on the drive to work. You explain the idea in your own words. It finds the soft spot and works on that.">
<style>{_CSS}</style>
</head>
<body>
<main>
<h1>{name}</h1>
<p class="say">Said FEE-drus.</p>
<p class="tag">It calls. You explain.</p>

<div class="call">
<small>Call from your own phone</small>
{number}
<p>{note}</p>
</div>

<p>A phone line for understanding something on the drive to work. Listening to a
podcast feels like understanding, until someone asks you to say it back. {name}
asks.</p>

<h2>How it goes</h2>
<ol>
<li>You call and say what you want to understand.</li>
<li>Before it tells you anything, it asks for your current picture, then pushes on the
soft spot.</li>
<li>If you like, it calls you back with a proper lesson, and opens with something you
actually said.</li>
</ol>
<p>A fuzzy explanation gets a follow-up question, not praise. Say <q>hang on</q> when
you're merging and it waits. It never asks you to look at anything.</p>

<h2>What it keeps</h2>
<p>{name} is an AI, and says so at the start of every call. It keeps a written
transcript so it can remember what you said. It does not keep recordings of your voice.
Your number is stored encrypted, and it only ever calls a number that called it first
and asked.</p>
<p>To delete everything, say <q>delete my data</q> on any call. The transcripts, topics
and lessons are removed while you're on the line. To stop the calls, say <q>stop
calling me</q>.</p>

<h2>Why the name</h2>
<p>In Plato's <i>Phaedrus</i>, two people leave the city and talk an idea through on
the way. Its best-known argument is that writing only gives the appearance of wisdom,
because words on a page can't answer when you question them.</p>
</main>
<footer>
Free software under the AGPL 3.0 license.
<a href="{escape(source_url)}">Read the source code.</a>
</footer>
</body>
</html>
"""
