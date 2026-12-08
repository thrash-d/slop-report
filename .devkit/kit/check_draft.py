"""Check a draft against the house style guide.

Vendored from thrash-d/house-style check/check_draft.py. Edit it there, then
copy it here; devkit.ps1 update puts it in each repo's .devkit/kit/.

Vale with the dev-kit styles catches word-level tells. This script adds the
checks a word list can't make: banned characters, chat and placeholder
residue, sentence-length sameness, stacked one-line paragraphs, and store
field limits. Each finding names the guide chapter that explains it.

Exit code 0 means no findings, 1 means findings, 2 means bad arguments.
"""

import argparse
import re
import shutil
import statistics
import subprocess
import sys
from pathlib import Path

# Lives in house-style/check/ and, through dev-kit, in each repo's .devkit/kit/.
HERE = Path(__file__).resolve().parent
VALE_INI = next(
    (p for p in (HERE / "vale.ini", HERE.parent / ".devkit" / "kit" / "vale.ini") if p.exists()),
    HERE / "vale.ini",
)

# Field limits per profile, in characters. Microsoft's are from Microsoft
# Learn; the others are each store's published limits (chapter 09).
LIMITS = {
    "ms-description": 10000,
    "ms-short": 1000,
    "ms-feature": 200,
    "ms-whatsnew": 1500,
    "steam-short": 300,
    "chrome-summary": 132,
    "play-short": 80,
    "play-title": 30,
    "x-post": 280,
}

# Profiles whose text is one plain-text field, so Markdown is a leak.
PLAIN_TEXT = {p for p in LIMITS} | {"ui"}

CHAR_RULES = [
    ("·", "middle dot", "00"),
    ("—", "em dash", "00"),
    ("–", "en dash", "01"),
    ("‘", "curly quote", "00"),
    ("’", "curly apostrophe", "00"),
    ("“", "curly quote", "00"),
    ("”", "curly quote", "00"),
    ("→", "arrow glyph", "01"),
    ("≈", "approximately sign", "01"),
    ("─", "box-drawing line", "01"),
    ("✅", "check mark emoji", "00"),
    ("✔", "check mark", "00"),
    ("✨", "sparkles emoji", "00"),
]

EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")

# Bold, italic and script letters from the math block, used to fake styling
# where a field takes plain text only. Screen readers spell them out or skip them.
STYLED = re.compile("[\U0001D400-\U0001D7FF]+")

HEADING = re.compile(r"^#{1,6}\s+(.+)$", re.MULTILINE)
SMALL_WORDS = {"a", "an", "and", "as", "at", "but", "by", "for", "in", "of",
               "on", "or", "the", "to", "vs", "with"}

RESIDUE = [
    (r"\b(?:Sure|Certainly|Absolutely),? here(?:'s| is)\b", "chat opener"),
    (r"\bAs an AI\b", "chat residue"),
    (r"\bI hope this (?:helps|email finds you)\b", "chat closer"),
    (r"\b(?:Let me know|Feel free to reach out) if\b", "chat closer"),
    (r"\bGreat question\b", "chat opener"),
    (r"\[(?:Your|Insert|Company|Name|Product)[^\]]*\]", "placeholder"),
    (r"\b[A-Z]{2,}_[A-Z_]{2,}_HERE\b", "placeholder"),
    (r"\b20\d\d-XX-XX\b", "placeholder date"),
    (r"\bLorem ipsum\b", "placeholder text"),
    (r"utm_source=chatgpt\.com", "citation residue"),
    (r"oaicite|turn\d+search\d+|contentReference", "citation residue"),
    (r"^Subject:", "stray subject line"),
]

CLOSING_HEADINGS = re.compile(
    r"^#+\s*(?:conclusion|final thoughts|key takeaways|summary|wrapping up|the bottom line)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

SENTENCE = re.compile(r"[^.?!\n]+[.?!]")


def blank(match):
    return "\n" * match.group(0).count("\n")


def strip_examples(text):
    """Blank out code and vale-off example blocks, keeping line numbers."""
    text = re.sub(r"<!-- vale off -->.*?<!-- vale on -->", blank, text, flags=re.DOTALL)
    text = re.sub(r"```.*?```", blank, text, flags=re.DOTALL)
    return re.sub(r"`[^`\n]+`", "", text)


def line_of(text, index):
    return text.count("\n", 0, index) + 1


def check_chars(text, findings):
    for ch, name, chapter in CHAR_RULES:
        for m in re.finditer(re.escape(ch), text):
            findings.append((line_of(text, m.start()), f"{name} ({chapter})"))
    for m in EMOJI.finditer(text):
        findings.append((line_of(text, m.start()), f"emoji {m.group(0)!r} (00)"))
    for m in re.finditer(r"!(?=\s|$)", text):
        findings.append((line_of(text, m.start()), "exclamation mark (00)"))
    for m in STYLED.finditer(text):
        findings.append((line_of(text, m.start()), "styled math letters (01)"))


def check_headings(text, findings):
    """Flag Title Case headings. Proper nouns alone can't trip it: it needs
    three capitalized words after the first and no lowercase long word."""
    for m in HEADING.finditer(text):
        words = re.findall(r"[A-Za-z][A-Za-z'-]*", m.group(1))[1:]
        words = [w for w in words if w.lower() not in SMALL_WORDS]
        caps = [w for w in words if w[0].isupper() and not w.isupper()]
        lower = [w for w in words if w[0].islower()]
        if len(caps) >= 3 and not lower:
            findings.append((line_of(text, m.start()), "Title Case heading, use sentence case (01)"))


def check_residue(text, findings):
    # Quoted strings are someone else's words, like a guide naming a tell.
    text = re.sub(r'"[^"\n]+"', lambda m: " " * len(m.group(0)), text)
    for pattern, name in RESIDUE:
        for m in re.finditer(pattern, text, re.IGNORECASE | re.MULTILINE):
            findings.append((line_of(text, m.start()), f"{name}: {m.group(0)!r} (01)"))
    for m in CLOSING_HEADINGS.finditer(text):
        findings.append((line_of(text, m.start()), f"closing section {m.group(0).strip()!r} (01)"))


def check_rhythm(text, findings):
    """Flag runs of same-length sentences and stacked one-line paragraphs."""
    paragraphs = [p for p in re.split(r"\n\s*\n", text) if p.strip()]
    prose = [p for p in paragraphs if not re.match(r"\s*(?:[-*|#>]|\d+\.)", p)]

    sentences = [s.strip() for p in prose for s in SENTENCE.findall(p)]
    lengths = [len(s.split()) for s in sentences]
    for i in range(len(lengths) - 4):
        run = lengths[i:i + 5]
        if min(run) >= 6 and statistics.pstdev(run) < 1.5:
            start = text.find(sentences[i])
            findings.append((line_of(text, start), f"5 sentences in a row of about {run[0]} words, from {sentences[i][:40]!r} (01)"))
            break

    single = 0
    for p in prose:
        if len(SENTENCE.findall(p)) == 1 and "\n" not in p.strip() and len(p.split()) <= 10:
            single += 1
            if single == 3:
                findings.append((line_of(text, text.find(p)), "3 short one-line paragraphs in a row (01)"))
        else:
            single = 0


def check_markdown(text, findings):
    for pattern, name in [(r"\*\*[^*\n]+\*\*", "bold"), (r"^#+ ", "heading"), (r"^---$", "rule"), (r"^\s*[-*] ", "bullet")]:
        m = re.search(pattern, text, re.MULTILINE)
        if m:
            findings.append((line_of(text, m.start()), f"Markdown {name} in a plain-text field (01)"))


def check_limit(text, profile, findings):
    limit = LIMITS.get(profile)
    if limit is None:
        return
    fields = text.splitlines() if profile == "ms-feature" else [text.strip()]
    for n, field in enumerate(fields, 1):
        if len(field) > limit:
            findings.append((n if profile == "ms-feature" else 0, f"{len(field)} characters, limit {limit} for {profile} (09)"))


def run_vale(path):
    vale = shutil.which("vale")
    if not vale or not VALE_INI.exists():
        return ["vale not found, word-level checks skipped"]
    result = subprocess.run(
        [vale, "--config", str(VALE_INI), "--minAlertLevel=warning", "--output=line", str(path)],
        capture_output=True, text=True, check=False,
    )
    return [line for line in result.stdout.splitlines() if line.strip()]


def check_file(path, profile, use_vale):
    raw = path.read_text(encoding="utf-8")
    text = strip_examples(raw)
    findings = []
    check_chars(strip_examples(raw) if raw.count("vale off") else raw, findings)
    check_residue(text, findings)
    check_headings(text, findings)
    check_rhythm(text, findings)
    if profile in PLAIN_TEXT:
        check_markdown(raw, findings)
    check_limit(raw, profile, findings)
    # "(01)" names a chapter of the house-style guide, guide/01-*.md.
    findings = [(line, re.sub(r"\((\d\d)\)$", r"(house-style \1)", msg)) for line, msg in findings]
    out = [f"{path}:{line}: {msg}" if line else f"{path}: {msg}" for line, msg in sorted(findings)]
    if use_vale and path.suffix.lower() in {".md", ".txt", ".html"}:
        out += run_vale(path)
    return out


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("files", nargs="+", type=Path)
    parser.add_argument("--profile", default="prose", choices=["prose", "ui", *LIMITS])
    parser.add_argument("--no-vale", action="store_true", help="skip the Vale pass")
    args = parser.parse_args()

    missing = [f for f in args.files if not f.is_file()]
    if missing:
        print(f"Not a file: {', '.join(map(str, missing))}", file=sys.stderr)
        return 2

    lines = []
    for path in args.files:
        lines += check_file(path, args.profile, not args.no_vale)
    print("\n".join(lines) if lines else "No findings.")
    return 1 if lines else 0


if __name__ == "__main__":
    sys.exit(main())
