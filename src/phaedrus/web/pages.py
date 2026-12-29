"""The public pages: the landing page, the privacy policy, and the terms.

GitHub Pages hosts them at phaedrus.live. `python -m phaedrus.web.pages site`
writes the files, and .github/workflows/pages.yml publishes them on every push
to main. The app serves the same pages at its own address.

Plain HTML built from strings. No templates, no scripts, no outside fonts, so the
page loads nothing from anyone else and there is nothing to keep up to date.

The section on texts is what phone carriers read when they review the number for
texting. Keep it in step with what the code does: how a caller agrees, how often
we text, and how STOP and HELP work.
"""

from __future__ import annotations

import sys
from html import escape
from pathlib import Path
from urllib.parse import urlsplit

from phaedrus.config import Settings, get_settings

_STYLE = """
:root {
  --paper: #f6f1e7; --ink: #1d1a16; --soft: #5f574c; --rule: #d9cfbd;
  --accent: #9a3b1f; --card: #fffaf0;
}
@media (prefers-color-scheme: dark) {
  :root {
    --paper: #16130f; --ink: #efe7d8; --soft: #a79c8b; --rule: #3a332a;
    --accent: #e8926f; --card: #1f1b16;
  }
}
* { box-sizing: border-box; }
html { -webkit-text-size-adjust: 100%; }
body {
  margin: 0; background: var(--paper); color: var(--ink);
  font: 1.0625rem/1.65 Charter, "Bitstream Charter", "Iowan Old Style", Georgia, serif;
}
main, header, footer { max-width: 40rem; margin: 0 auto; padding: 0 1.5rem; }
header { padding-top: 4.5rem; }
.name { font-size: 1rem; letter-spacing: 0.14em; text-transform: uppercase; color: var(--soft); }
.name a { color: inherit; text-decoration: none; }
h1 {
  font-size: clamp(2.5rem, 9vw, 4rem); line-height: 1.05; margin: 1.25rem 0 1rem;
  font-weight: 600;
}
h1 em { color: var(--accent); font-style: italic; }
.lede { font-size: 1.25rem; color: var(--soft); margin: 0; }
h2 { font-size: 1.5rem; line-height: 1.25; margin: 3.25rem 0 0.75rem; font-weight: 600; }
h3 { font-size: 1.0625rem; margin: 1.75rem 0 0.25rem; }
p { margin: 0 0 1rem; }
a { color: var(--accent); text-underline-offset: 0.15em; }
ul, ol { padding-left: 1.25rem; margin: 0 0 1rem; }
li { margin-bottom: 0.4rem; }
.call {
  margin: 2.5rem 0 0; padding: 1.5rem; background: var(--card);
  border: 1px solid var(--rule); border-radius: 0.5rem;
}
.call .label {
  font-size: 0.875rem; letter-spacing: 0.1em; text-transform: uppercase; color: var(--soft);
}
.call .number {
  display: block; margin: 0.25rem 0 0.5rem; font-size: clamp(2rem, 8vw, 2.75rem);
  font-weight: 600; color: var(--ink); text-decoration: none; font-variant-numeric: tabular-nums;
}
.call p { margin: 0; color: var(--soft); font-size: 1rem; }
blockquote {
  margin: 1rem 0; padding: 0.25rem 0 0.25rem 1.25rem; border-left: 3px solid var(--accent);
}
blockquote p { margin: 0 0 0.5rem; }
blockquote .who { color: var(--soft); font-style: italic; }
.sample {
  margin: 1rem 0; padding: 1rem 1.25rem; background: var(--card); border: 1px solid var(--rule);
  border-radius: 0.5rem; font: 0.9375rem/1.55 ui-sans-serif, system-ui, sans-serif;
  white-space: pre-line;
}
footer {
  margin-top: 4rem; padding-top: 1.5rem; padding-bottom: 3rem; border-top: 1px solid var(--rule);
  color: var(--soft); font-size: 0.9375rem;
}
footer p { margin: 0 0 0.5rem; }
"""


def spoken_number(e164: str) -> str:
    """+18882494144 as (888) 249-4144. Anything else is shown as it is."""
    digits = e164.removeprefix("+1")
    if len(digits) == 10 and digits.isdigit():
        return f"({digits[:3]}) {digits[3:6]}-{digits[6:]}"
    return e164


def _number_link(settings: Settings, css_class: str = "") -> str:
    number = settings.twilio_phone_number
    if not number:
        return "the number, once it is published here"
    attr = f' class="{css_class}"' if css_class else ""
    return f'<a{attr} href="tel:{escape(number)}">{escape(spoken_number(number))}</a>'


def _mail(settings: Settings) -> str:
    address = escape(settings.contact_email)
    return f'<a href="mailto:{address}">{address}</a>'


def _page(settings: Settings, *, title: str, description: str, path: str, body: str) -> str:
    name = escape(settings.agent_name)
    operator = escape(settings.operator_name)
    source = escape(settings.source_url)
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title>
<meta name="description" content="{escape(description)}">
<link rel="canonical" href="{escape(settings.site_url + path)}">
<style>{_STYLE}</style>
</head>
<body>
{body}
<footer>
<p>{name} is run by {operator}. Write to {_mail(settings)}.</p>
<p><a href="/">Home</a> · <a href="/privacy">Privacy</a> · <a href="/terms">Terms</a> ·
<a href="{source}">Source code</a> (AGPL-3.0)</p>
</footer>
</body>
</html>
"""


def home(settings: Settings) -> str:
    name = escape(settings.agent_name)
    minutes = round(settings.lesson_minutes)
    body = f"""<header>
<div class="name">{name}</div>
<h1>It calls. <em>You explain.</em></h1>
<p class="lede">A phone line for adults who want to understand something on the drive to work.</p>
<div class="call">
<div class="label">Call from any phone</div>
{_number_link(settings, "number")}
<p>Free while it is being tested. No app and no account. Your phone number is how it knows you.</p>
</div>
</header>
<main>

<h2>What happens on a call</h2>
<ol>
<li><strong>You pick the topic.</strong> How a mortgage works, why the sky is blue, what a
transformer does in a language model. Anything you have meant to understand.</li>
<li><strong>It asks you to explain it,</strong> in your own words, as far as you can get.
That shows where your understanding is solid and where it gets soft.</li>
<li><strong>It reads up while you drive.</strong> Ask for a call back in a few minutes and it
uses that time to read real sources and plan a lesson around the soft spot.</li>
<li><strong>It calls back and works on that spot,</strong> for about {minutes} minutes. It asks,
you answer, and it does not accept "yeah, that makes sense" as understanding.</li>
</ol>
<p>{name} is an AI. It says so at the start of a call, and it is built for a
hands-free phone in a car: short questions, room to think, and it waits if you say "hold on".</p>

<h2>When it calls you</h2>
<ul>
<li>It only ever calls a number that called it first and asked for a call.</li>
<li>If it reaches voicemail it hangs up and leaves no message.</li>
<li>Say <strong>"stop calling me"</strong> on any call and every future call is cancelled,
for good.</li>
</ul>

<h2 id="texts">Text messages</h2>
<p>Texts are optional, and off unless you turn them on. You can only turn them on
by voice, on a call you are part of. There is no web form, and nobody can sign up a number
other than the one they are calling from.</p>
<h3>How you agree</h3>
<p>At the end of a lesson, {name} asks:</p>
<blockquote>
<p>"Want me to text you a short summary and the links I used after each lesson? It's one
text per lesson, to this number. Message and data rates may apply, and you can reply STOP
at any time."</p>
<p class="who">You answer out loud. Only a clear yes turns texts on. We store the words you
used to agree, with the date and the call they came from.</p>
</blockquote>
<h3>What you get</h3>
<p>One text after each lesson, sent to the number you called from. It says what you had
solid, what was shaky, and gives the links to the sources the lesson was built on. For example:</p>
<div class="sample">{name}: How a mortgage works.
Solid: what principal and interest are.
Shaky: why early payments are mostly interest.
Sources: https://example.org/amortization
Reply STOP to stop, HELP for help.</div>
<ul>
<li><strong>How often:</strong> one message per lesson you take. No lesson, no text. We never
send marketing or promotions.</li>
<li><strong>Cost:</strong> we charge nothing for texts. Message and data rates from your
carrier may apply.</li>
<li><strong>To stop:</strong> reply <strong>STOP</strong> to any text, or say "stop texting
me" on a call. You get one message confirming it and nothing after that.</li>
<li><strong>For help:</strong> reply <strong>HELP</strong>, or write to {_mail(settings)}.</li>
<li>Agreeing to texts is not required to use {name}. The calls work the same without them.</li>
<li>We do not sell or share your phone number, or the fact that you agreed to texts, with
anyone for marketing. See the <a href="/privacy">privacy policy</a>.</li>
</ul>

<h2>What it keeps, and how to delete it</h2>
<p>It keeps your phone number (encrypted), a written transcript of what was said, your
topics, and the lesson plans built for you. It does not keep recordings of your voice.
The <a href="/privacy">privacy policy</a> has the full list.</p>
<p>To delete it all, write to {_mail(settings)} with the number you called from. We remove
the transcripts, topics, and lesson plans. If you asked us to stop calling, we keep only
that fact, so we never call the number again.</p>

<h2>What it is not</h2>
<p>It explains how things work. On health, legal, and money topics it will not advise you
on your own situation, and it is no substitute for someone qualified who can. It can also
be wrong: it reads real sources and tells you which ones, so you can check.</p>
<p>If you are driving, call hands-free. The lesson can wait for a red light. Traffic cannot.</p>

</main>"""
    return _page(
        settings,
        title=f"{settings.agent_name}: it calls, you explain",
        description=(
            "A phone line for adults who want to understand something on the drive to "
            "work. You pick the topic and explain it. It finds the soft spot and works on that."
        ),
        path="/",
        body=body,
    )


def privacy(settings: Settings) -> str:
    name = escape(settings.agent_name)
    operator = escape(settings.operator_name)
    body = f"""<header>
<div class="name"><a href="/">{name}</a></div>
<h1>Privacy</h1>
<p class="lede">What {name} keeps about you, who else handles it, and how to have it deleted.</p>
</header>
<main>

<p>{name} is a phone service run by {operator}. This policy covers the phone line at
{_number_link(settings)}, the text messages it sends, and this website.</p>

<h2>What we keep</h2>
<ul>
<li><strong>Your phone number.</strong> Stored encrypted. It is how the service recognises
you when you call again, and where it calls or texts you if you ask it to.</li>
<li><strong>A written transcript</strong> of what you and {name} said on each call.</li>
<li><strong>Your topics and lesson plans,</strong> including notes on which ideas you
explained well and which you did not, and the web sources each plan was built from.</li>
<li><strong>Your consent.</strong> The words you used when you agreed to a call back or to
texts, with the date and the call. If you tell us to stop, we keep that too.</li>
<li><strong>Call details:</strong> when each call started and ended, and what it cost us.</li>
</ul>
<p>We do not keep recordings of your voice. This website sets no cookies and runs no
analytics or tracking scripts.</p>

<h2>What we use it for</h2>
<p>To run your lessons: to pick up where you left off, to call you back when you ask, to
text you a summary if you agreed to that, and to keep the service working and within its
budget. We do not use it for advertising, and we do not build a profile of you for anyone
else.</p>

<h2>Who else handles it</h2>
<p>Running a phone call through an AI takes other companies' services. They process your
call for us, and only to provide the service:</p>
<ul>
<li><strong>Twilio</strong> carries the calls and texts, so it handles your phone number
and the call audio.</li>
<li><strong>Speech services</strong> (Microsoft Azure, Deepgram, or Google) turn your
speech into text and our replies into speech.</li>
<li><strong>AI model providers</strong> (Anthropic, Groq, or Google) receive the text of
the conversation to produce replies and plan lessons. They are not sent your phone number.</li>
<li><strong>Our hosting and database providers</strong> store the data listed above.</li>
</ul>
<p>We do not sell your information. We share it with nobody else, unless the law requires
us to.</p>

<h2>Text messages</h2>
<p>We text you only if you agreed to it out loud on a call, and only the lesson summaries
described on the <a href="/#texts">home page</a>. Reply STOP to any text to end them, or
HELP for help. Message and data rates may apply.</p>
<p><strong>No mobile information will be shared with third parties or affiliates for
marketing or promotional purposes.</strong> Your opt-in to text messages, and the consent
you gave, are not shared with or sold to any third party. The companies listed above handle
your number only to deliver the calls and texts you asked for.</p>

<h2>How long we keep it</h2>
<p>Until you ask us to delete it, or until the service closes, whichever comes first.</p>

<h2>Deleting your data</h2>
<p>Write to {_mail(settings)} with the phone number you called from. We delete your
transcripts, topics, and lesson plans. If you had asked us to stop calling or texting,
we keep only a record of that, so the number is never contacted again. You can also ask
for a copy of what we hold.</p>

<h2>Who this is for</h2>
<p>{name} is for adults. It is not meant for anyone under 18, and we do not knowingly keep
information about children. If you believe a child has used it, write to us and we will
delete what we have.</p>

<h2>Changes</h2>
<p>If this policy changes, the new version will be posted on this page. The history of
this page is public in the <a href="{escape(settings.source_url)}">source code</a>.</p>

</main>"""
    return _page(
        settings,
        title=f"Privacy · {settings.agent_name}",
        description=f"What {settings.agent_name} keeps about callers and how to delete it.",
        path="/privacy",
        body=body,
    )


def terms(settings: Settings) -> str:
    name = escape(settings.agent_name)
    operator = escape(settings.operator_name)
    body = f"""<header>
<div class="name"><a href="/">{name}</a></div>
<h1>Terms</h1>
<p class="lede">The short agreement between you and {operator} when you use {name}.</p>
</header>
<main>

<h2>The service</h2>
<p>{name} is an AI you talk to on the phone at {_number_link(settings)}. You pick a topic,
explain it in your own words, and it teaches toward the parts you were unsure of. It is
run by {operator}. By calling, you agree to these terms.</p>

<h2>Who can use it</h2>
<p>Adults, 18 or older, calling from a phone number that is their own. Call backs are
placed to numbers in the United States and Canada only.</p>

<h2>Calls from us</h2>
<p>We call you only when you asked for it on a call, at the number you called from. Say
"stop calling me" on any call and we will not call that number again.</p>

<h2>Text messages</h2>
<ul>
<li><strong>Program:</strong> {name} lesson summaries. After a lesson, one text saying what
you had solid, what was shaky, and the links to the sources used.</li>
<li><strong>Signing up:</strong> by saying yes when {name} asks on a call. There is no other
way to sign up, and it is not required to use the service.</li>
<li><strong>Frequency:</strong> one message per lesson you take.</li>
<li><strong>Cost:</strong> free from us. Message and data rates may apply.</li>
<li><strong>Stopping:</strong> reply STOP to any message. You will get one confirmation and
no further texts.</li>
<li><strong>Help:</strong> reply HELP, or write to {_mail(settings)}.</li>
<li>Carriers are not liable for delayed or undelivered messages.</li>
<li>How we handle your number is in the <a href="/privacy">privacy policy</a>.</li>
</ul>

<h2>Cost and limits</h2>
<p>{name} is free while it is being tested. If that changes, you will be told before you
are charged anything. To keep it available, each call is limited to
{round(settings.max_call_minutes)} minutes and each number to
{settings.max_calls_per_number_per_day} calls a day, and the line may be busy or closed
for the day when it has reached its budget.</p>

<h2>What it is not</h2>
<p>{name} is for learning. It is an AI and it can be wrong. It is not medical, legal,
financial, or other professional advice, and it does not replace emergency services. Check
anything that matters against the sources it names or with someone qualified.</p>
<p>If you call while driving, use hands-free and put the road first.</p>

<h2>Fair use</h2>
<p>Do not use the line to harass anyone, to try to break or overload it, or to have it
call a number that is not yours. We may block a number that does.</p>

<h2>No guarantees</h2>
<p>The service is provided as it is, with no warranty. It may be unavailable, change, or
close without notice. To the extent the law allows, {operator} is not liable for losses
that come from using it or relying on what it says.</p>

<h2>The software</h2>
<p>The code that runs {name} is free software under the AGPL-3.0 licence. You can read
it, run it, and change it: <a href="{escape(settings.source_url)}">source code</a>.</p>

<h2>Contact</h2>
<p>{operator}, {_mail(settings)}.</p>

</main>"""
    return _page(
        settings,
        title=f"Terms · {settings.agent_name}",
        description=f"The terms for using {settings.agent_name}, including its text messages.",
        path="/terms",
        body=body,
    )


def not_found(settings: Settings) -> str:
    name = escape(settings.agent_name)
    body = f"""<header>
<div class="name"><a href="/">{name}</a></div>
<h1>Nothing here.</h1>
<p class="lede">That page does not exist. <a href="/">Go to the front page</a>.</p>
</header>"""
    return _page(
        settings,
        title=f"Not found · {settings.agent_name}",
        description="That page does not exist.",
        path="/",
        body=body,
    )


def build(settings: Settings, out: Path) -> list[Path]:
    """Write the pages as a static site. Returns the files written.

    Each page is a folder with an index.html, so /privacy works on any static
    host without rewrite rules.
    """
    files = {
        "index.html": home(settings),
        "privacy/index.html": privacy(settings),
        "terms/index.html": terms(settings),
        "404.html": not_found(settings),
        # Tells GitHub Pages which domain this site answers to.
        "CNAME": (urlsplit(settings.site_url).hostname or "") + "\n",
        # Serve the files as they are, without running them through Jekyll.
        ".nojekyll": "",
    }
    written = []
    for name, content in files.items():
        path = out / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        written.append(path)
    return written


if __name__ == "__main__":
    for written in build(get_settings(), Path(sys.argv[1] if len(sys.argv) > 1 else "site")):
        print(written)
