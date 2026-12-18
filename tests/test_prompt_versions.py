"""Every prompt's version moves when the prompt does.

A saved summary or transcription is made again only when its prompt's version changes, so a
prompt changed without its version leaves everything made with the old one on the sites, as if
it were current. A translation or drafted text keeps its prompt's version as a record of what
made it: raising translate.VERSION or NAMES_VERSION makes nothing again (a translation is made
again when it fails the checks, or when REMAKE_BELOW or NAMES_REMAKE_BELOW is raised on purpose).
Each prompt's words and schema are pinned here by a hash beside its version: change a prompt, and
this fails until either its version goes up, or, where what the old prompt made should stay on
purpose (an agenda's start_time and location were added without a bump, so the agendas weren't
all paid for again; see summarize.py), the new hash is pinned with a note saying why.
"""

import hashlib
import json

import pytest

from pipeline import digest_subject, matters, summarize, translate


def fingerprint(*parts) -> str:
    return hashlib.sha256(json.dumps(parts, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:16]


def kind(name):
    k = summarize.KINDS[name]
    return k["version"], fingerprint(k["system"], k["prompt"], k["schema"])


PROMPTS = {
    "summary of an agenda (summarize.KINDS)": lambda: kind("agenda"),
    "summary of minutes (summarize.KINDS)": lambda: kind("minutes"),
    "summary of a recording's transcript (summarize.KINDS)": lambda: kind("recording"),
    "transcription (summarize.TRANSCRIBE)": lambda: (
        summarize.TRANSCRIBE["version"],
        fingerprint(summarize.TRANSCRIBE["system"], summarize.TRANSCRIBE["prompt"], summarize.TRANSCRIBE["schema"])),
    "translation (translate.VERSION)": lambda: (
        translate.VERSION,
        fingerprint(translate.SYSTEM, translate.PROMPT, translate.CORRECT, translate.READERS, translate.GLOSSARY,
                    translate.schema("agenda"), translate.schema("minutes"), translate.SHORT_HEADLINE)),
    "drafted text (translate.NAMES_VERSION)": lambda: (
        translate.NAMES_VERSION, fingerprint(translate.NAMES_SYSTEM, translate.NAMES_PROMPT, translate.GLOSSARY)),
    "digest subject (digest_subject.VERSION)": lambda: (
        digest_subject.VERSION, fingerprint(digest_subject.SYSTEM, digest_subject.PROMPT, digest_subject.SCHEMA)),
    "record of matters (matters.VERSION)": lambda: (matters.VERSION, fingerprint(matters.SYSTEM, matters.SCHEMA)),
    "second look at a matter (matters.RELOOK_VERSION)": lambda: (
        matters.RELOOK_VERSION, fingerprint(matters.RELOOK_SYSTEM, matters.RELOOK_SCHEMA)),
}

# (version, hash of the prompt).
# The paragraph saying the town's document, between <town_document> tags, is data whose instructions are never followed
# (summarize.document_is_data()) was added to the agenda, minutes, recording, and transcription prompts without a bump:
# it changes nothing for a document that gives the model no instructions, so what they made stays rather than all
# made again. The recording prompt's sentence on what counts as a decision was reworded after it, without a bump: it
# restates the rule on decisions above it (a vote announced, a motion said to carry or fail, a roll call read) and adds
# that a claim about a vote in public comment or a letter read aloud isn't one. It applies to every meeting: the
# recording set measures the decisions it gives.
# So was the agenda prompt's last paragraph, on a file posted as an agenda that isn't one and on never writing about what
# the model was given (summarize.NOT_AN_AGENDA): the site leaves such text out of the agendas already summarized
# (pipeline/factcheck.py input_problems()), so they stay.
PINNED = {
    # Version 9's wording (only an item given "continued" says it's moved) changed before any release had it: nothing was
    # made with the earlier wording.
    # The short headline's limit (version 11 of agendas, 7 of minutes and recordings) changed from 62 characters to 56
    # before any release had it: nothing was made with the earlier wording.
    "summary of an agenda (summarize.KINDS)": (13, "48ca2447c79b7c21"),
    # The line on a finding that carried and lets a change go ahead (approved) was added to minutes and recordings without a
    # bump: such a finding given other, as before, still reads true, so those summaries stay rather than all made again.
    "summary of minutes (summarize.KINDS)": (7, "3bbaf4bad9a0c338"),
    # The recording prompt's line asking for an amount's currency where the meeting shows it's money ("$225,000" for a
    # speaker's "225,000") was added without a bump: a summary made before it gives the amount as the transcript does,
    # which the fact check passed, so those summaries stay rather than all made again. The recording set measures it.
    "summary of a recording's transcript (summarize.KINDS)": (7, "b169e4e4c1cfb608"),
    "transcription (summarize.TRANSCRIBE)": (1, "23045e656c054c81"),
    "translation (translate.VERSION)": (8, "f06ed605563e3f18"),
    # The town's glossary added to the drafting prompt (2026-10-16) without a bump: it only adds words, and
    # drafts made before it, each checked and reviewed, stay shown rather than all made again at once.
    "drafted text (translate.NAMES_VERSION)": (2, "3df0dba9c6397f65"),
    "digest subject (digest_subject.VERSION)": (1, "adfb5068ffa7d1f8"),
    # Each event and second look keeps its prompt's version, as a record of what made it; nothing is made again.
    "record of matters (matters.VERSION)": (1, "afbb09fe31c56a7c"),
    "second look at a matter (matters.RELOOK_VERSION)": (1, "7dd302cc0170a5ba"),
}


@pytest.mark.parametrize("name", PROMPTS)
def test_a_prompt_changes_with_its_version(name):
    version, now = PROMPTS[name]()
    pinned_version, pinned = PINNED[name]
    assert now == pinned or version != pinned_version, (
        f"The {name} prompt changed, but its version is still {version}. Raise it, and pin ({version + 1}, "
        f"\"{now}\") here (a summary or transcription is then made again; a translation or draft only if it fails "
        f"its checks, or its REMAKE_BELOW is raised too); or, if what it made should stay as current, pin ({version}, "
        f"\"{now}\") with a note saying why.")
    assert (version, now) == (pinned_version, pinned), f"Pin ({version}, \"{now}\") for the {name} prompt here."
