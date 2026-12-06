"""Fail on fonts that read as AI-made or template UI.

The list lives next to this file in slop-fonts.json. The check looks at font
settings in CSS, HTML, XAML, C#, JS/TS, Python, Godot scenes and resources,
and at font files checked into the repo. Exit codes: 0 clean, 1 findings,
3 bad config.

    python .devkit/kit/check_fonts.py              # whole repo
    python .devkit/kit/check_fonts.py path/a.css   # just these files

Arial, Helvetica and Roboto are allowed as a fallback later in a font stack,
never as the first family. A line containing "devkit-allow: slop-font" is
skipped. A repo can allow a name with .devkit/fonts.json: {"allow": ["Lato"]}.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from pathlib import Path

EXCLUDE_DIRS = {
    ".git", ".devkit", "node_modules", "dist", "build", "bin", "obj",
    "__pycache__", ".venv", "venv", ".godot", ".next", ".pytest_cache",
    ".mypy_cache", ".ruff_cache",
}
TEXT_EXT = {
    ".css", ".scss", ".sass", ".less", ".html", ".htm", ".svg", ".xaml",
    ".axaml", ".cs", ".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".vue",
    ".svelte", ".py", ".tres", ".tscn", ".gd", ".json", ".toml", ".yml",
    ".yaml",
}
FONT_EXT = {".ttf", ".otf", ".woff", ".woff2", ".ttc"}
MAX_BYTES = 2_000_000
ALLOW_MARK = "devkit-allow: slop-font"

# Weight and style words dropped from the end of a name, so that
# "Poppins-SemiBold" and "InterVariable" reduce to the family.
STYLE_WORDS = (
    "variablefont", "variable", "var", "vf", "regular", "italic", "oblique",
    "thin", "hairline", "extralight", "ultralight", "light", "book", "normal",
    "medium", "semibold", "demibold", "bold", "extrabold", "ultrabold",
    "black", "heavy", "roman", "upright", "wght", "opsz", "latin", "subset",
)

# Where a font family is named. Each pattern's group 1 is the value.
VALUE_PATTERNS = [
    re.compile(r"font-family\s*:\s*([^;{}]+)", re.I),
    re.compile(r"""\bfont-family\s*=\s*["']([^"']+)""", re.I),
    re.compile(r"""\bFontFamily\s*=\s*["']([^"']+)""", re.I),
    re.compile(r"<FontFamily[^>]*>([^<]+)</FontFamily>", re.I),
    re.compile(r"""\bnew\s+(?:System\.Windows\.Media\.)?FontFamily\s*\(\s*@?["']([^"']+)""", re.I),
    re.compile(r"""\bfontFamily\s*[:=]\s*(\[[^\]]*\]|["'][^"']+["'])""", re.I),
    re.compile(r"""\b(?:sans|serif|mono|display|heading|body)\s*:\s*(\[[^\]]*\])""", re.I),  # Tailwind theme
    re.compile(r"""\bfont_family\s*[:=]\s*["']([^"']+)""", re.I),
    re.compile(r"""[?&]family=([^&"'\s)]+)""", re.I),
    re.compile(r"""@import\s+["']?@?fontsource(?:-variable)?/([\w-]+)""", re.I),
    re.compile(r"""\btruetype\s*\(\s*r?["']([^"']+)""", re.I),
    re.compile(r"""\bnext/font/google["'].*?\{([^}]*)\}""", re.I),
]
# Font file paths named anywhere, for example in a Godot .tres or an @font-face src.
FILE_REF = re.compile(r"""([\w .\-/\\\[\]]+\.(?:ttf|otf|woff2?|ttc))\b""", re.I)


def norm(name: str) -> str:
    """Reduce a family or file name to lowercase letters and digits, minus style words."""
    name = name.replace("\\", "/").rsplit("/", 1)[-1]
    name = re.sub(r"\.(ttf|otf|woff2?|ttc)$", "", name, flags=re.I)
    name = re.sub(r"\[[^\]]*\]", "", name)  # Inter[wght].ttf
    name = re.sub(r"#.*$", "", name)  # pack://...#Inter
    s = re.sub(r"[^a-z0-9]", "", name.lower())
    s = re.sub(r"\d+$", "", s)  # Jersey10 stays a name, but Inter18pt-Bold loses digits below
    changed = True
    while changed and s:
        changed = False
        for w in STYLE_WORDS:
            if s.endswith(w) and len(s) > len(w):
                s = s[: -len(w)]
                s = re.sub(r"\d+pt$", "", s)
                changed = True
    return s


def load_config(kit_dir: Path, root: Path) -> tuple[dict[str, str], set[str]]:
    try:
        data = json.loads((kit_dir / "slop-fonts.json").read_text(encoding="utf-8"))
        ban = {norm(b["name"]): b["name"] for b in data["ban"]}
        fallback = {norm(n) for n in data.get("fallback_ok", [])}
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise SystemExit(f"check_fonts: bad slop-fonts.json: {e}") from None
    local = root / ".devkit" / "fonts.json"
    if local.is_file():
        try:
            for n in json.loads(local.read_text(encoding="utf-8")).get("allow", []):
                ban.pop(norm(n), None)
        except (OSError, ValueError, AttributeError) as e:
            raise SystemExit(f"check_fonts: bad .devkit/fonts.json: {e}") from None
    return ban, fallback


def split_families(value: str) -> list[str]:
    """Turn a font stack, a JS array, a Google Fonts family list or a XAML list into names."""
    value = value.split("!important")[0]
    if "+" in value or ":" in value and "," not in value:  # Google Fonts URL: Open+Sans:wght@400|Inter
        value = re.sub(r":[^|&]*", "", value).replace("+", " ")
    parts = re.split(r"[,|]", value)
    out = []
    for p in parts:
        p = re.sub(r"(?i)\b(?:weight|subsets|variable)\s*:.*", "", p)
        p = p.strip().strip("[](){}").strip().strip("'\"`").strip()
        p = re.sub(r"(?i)^pack://[^#]*#", "", p)
        p = re.sub(r"(?i)^(?:\./|/)?(?:fonts?/)?[^#]*#", "", p)
        if p:
            out.append(p)
    return out


def check_line(line: str, ban: dict[str, str], fallback: set[str]) -> list[str]:
    hits: list[str] = []
    for pat in VALUE_PATTERNS:
        for m in pat.finditer(line):
            value = m.group(1)
            if "next/font/google" in pat.pattern:
                value = ",".join(re.findall(r"\b([A-Z][A-Za-z0-9_]+)\b", value))
            for i, fam in enumerate(split_families(value)):
                key = norm(fam.replace("_", " "))
                if key in ban and not (i > 0 and key in fallback):
                    hits.append(ban[key])
    for m in FILE_REF.finditer(line):
        key = norm(m.group(1))
        if key in ban and key not in fallback:
            hits.append(ban[key])
    return sorted(set(hits))


def iter_files(root: Path, paths: list[str]) -> list[Path]:
    if paths:
        return [Path(p) for p in paths if Path(p).is_file()]
    out = []
    wanted = TEXT_EXT | FONT_EXT
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in EXCLUDE_DIRS]
        out.extend(Path(dirpath) / f for f in filenames if Path(f).suffix.lower() in wanted)
    return out


def scan(root: Path, files: list[Path], ban: dict[str, str], fallback: set[str]) -> list[str]:
    findings = []
    for f in files:
        rel = f.relative_to(root) if f.is_absolute() and f.is_relative_to(root) else f
        if f.suffix.lower() in FONT_EXT:
            key = norm(f.name)
            if key in ban:
                findings.append(f"{rel}: font file for banned family {ban[key]}")
            continue
        try:
            if f.stat().st_size > MAX_BYTES:
                continue
            text = f.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for n, line in enumerate(text.splitlines(), 1):
            if ALLOW_MARK in line:
                continue
            for fam in check_line(line, ban, fallback):
                findings.append(f"{rel}:{n}: banned font {fam}")
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("paths", nargs="*", help="files to check (default: the whole repo)")
    ap.add_argument("--root", default=".", help="repo root (default: current folder)")
    args = ap.parse_args(argv)
    root = Path(args.root).resolve()
    try:
        ban, fallback = load_config(Path(__file__).resolve().parent, root)
    except SystemExit as e:
        print(e, file=sys.stderr)
        return 3
    findings = scan(root, iter_files(root, args.paths), ban, fallback)
    for line in findings:
        print(line)
    if findings:
        print(f"{len(findings)} banned font use(s). Pick from claude/design-rules/slop-fonts.md in dev-kit.")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
