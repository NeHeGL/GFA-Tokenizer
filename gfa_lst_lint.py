"""Static lint for GFA-BASIC .lst listings before tokenization.

Catches common decompiler artifacts and structural problems the real 3.6TT
compiler often reports only as "structure errors" or silent crashes.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from gfa_tokenizer import GfaTokenizeError, _NEW378_KEYWORDS, _SIMPLE_KEYWORDS


class GfaLintError(GfaTokenizeError):
    """Listing failed strict lint (inherits GfaTokenizeError for CLI reuse)."""


@dataclass(frozen=True)
class LintIssue:
    lineno: int
    code: str
    message: str
    line: str

    def format(self) -> str:
        return f"line {self.lineno}: [{self.code}] {self.message}"


# Statement keywords that may start a line (after optional label).
_STMT_FIRST = frozenset(
    k.upper() for k in _SIMPLE_KEYWORDS
) | frozenset(k.upper() for k in _NEW378_KEYWORDS) | {
    "PROCEDURE", "FUNCTION", "RETURN", "GOSUB", "INLINE", "DEFFN", "DEFFN(",
    "OPTION", "ENDPROC", "ENDSUB", "ENDFUNCTION", "ENDFUNC", "SWITCH",
    "ENDSWITCH", "OTHERWISE", "EXIT", "BREAK", "CONTINUE", "USING",
    "TRAP", "MENU", "EDIT", "FORM", "WIND", "WINDSET", "WINDCLOSE",
    "LABEL", "LET", "DATA", "REM", "DEFINT", "DEFFLT", "DEFDBL", "DEFSNG",
    "DEFBYT", "DEFWRD", "DEFBIT", "DEFSTR", "MERGE", "SAVE", "RUN", "NEW",
    "MOUNT", "SOUND", "MOUSE", "MOUSEOFF", "MOUSEON",
}

_BLOCK_OPEN = {
    "IF": "ENDIF",
    "FOR": "NEXT",
    "SELECT": "ENDSELECT",
    "WHILE": "WEND",
    "DO": ("LOOP", "UNTIL"),
    "REPEAT": "UNTIL",
    "SWITCH": "ENDSWITCH",
}
_BLOCK_CLOSE = {
    "ENDIF", "NEXT", "ENDSELECT", "WEND", "ENDWHILE", "LOOP", "ENDLOOP",
    "UNTIL", "ENDSWITCH", "ENDPROC", "ENDSUB", "ENDFUNCTION", "ENDFUNC",
}
# ELSE / ELSEIF / CASE do not pop the IF/SELECT stack.

_DECOMPILER_ARTIFACTS: list[tuple[re.Pattern[str], str, str]] = [
    (re.compile(r"^\s*CONSTR\s*\(", re.I), "decompiler_stub", "CONSTR(...) is not GFA source (decompiler register helper)"),
    (re.compile(r"^\s*PXSTR\b", re.I), "decompiler_stub", "PXSTR is not a GFA statement"),
    (re.compile(r"^\s*PUSH\s+REAL\s*\(", re.I), "decompiler_stub", "PUSH REAL(...) is not GFA source"),
    (re.compile(r"^\s*\$\d+\s*$"), "decompiler_stub", "bare $nnn metacommand line is not valid listing text"),
    (re.compile(r"^\s*INKEY\s*\$\s*<>\s*[\"']{2}\s*$", re.I), "expr_only", "INKEY$<>\"\" alone is an expression, not a statement"),
]

_ASSIGN_RE = re.compile(
    r"^(?:[\w.@][\w.$%&#|!]*(?:\([^)]*\))?|[A-Z]+\{[^}]+\})\s*=",
    re.IGNORECASE,
)
_LABEL_RE = re.compile(r"^\s*(?:>\s*)?([A-Za-z_][\w]*)\s*:\s*(.*)$")
_PROC_RE = re.compile(r"^\s*>?\s*(?:PROCEDURE|FUNCTION)\s+([A-Za-z0-9_][A-Za-z0-9_.]*)", re.I)
_DIM_ARRAY_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(", re.I)
_CALL_RE = re.compile(r"(?<![\w.])([A-Za-z_][\w.]*)\s*\(")


def _resource_tables() -> tuple[set[str], set[str]]:
    """Builtin statement/call names from detokenizer JSON tables (if present)."""
    base = Path(__file__).parent
    detok = base.parent / "GFA Detokenizer"
    paths = [base / "gfa_token_tables.json", detok / "gfa_token_tables.json"]
    pft_names: set[str] = set()
    sft_names: set[str] = set()
    for p in paths:
        if not p.exists():
            continue
        t = json.loads(p.read_text(encoding="utf-8"))
        for i, name in enumerate(t.get("gfapft", [])):
            if name and name.strip():
                pft_names.add(name.split("(", 1)[0].strip().upper())
        for i, name in enumerate(t.get("gfasft", [])):
            if name and name.strip():
                sft_names.add(name.split("(", 1)[0].strip().upper())
        p378 = p.parent / "gfa_token_tables_378.json"
        if p378.exists():
            t378 = json.loads(p378.read_text(encoding="utf-8"))
            for name in t378.get("pft", {}).values():
                pft_names.add(name.split("(", 1)[0].strip().upper())
            for name in t378.get("sft", {}).values():
                sft_names.add(name.split("(", 1)[0].strip().upper())
        break
    try:
        from gfa_378_tables import NEW_PFT, NEW_SFT

        for k in NEW_PFT:
            pft_names.add(k.split("(", 1)[0].strip().upper())
        for k in NEW_SFT:
            sft_names.add(k.split("(", 1)[0].strip().upper())
    except ImportError:
        pass
    builtins = pft_names | sft_names | _STMT_FIRST
    builtins.update(
        {
            "ABS", "INT", "SGN", "SIN", "COS", "TAN", "LOG", "EXP", "SQR", "RND",
            "LEN", "MID", "LEFT", "RIGHT", "INSTR", "VAL", "STR", "CHR", "ASC",
            "HEX", "OCT", "BIN", "RND", "RANDOMIZE", "TIMER", "XBIOS", "BIOS",
            "GEMDOS", "GEMSYS", "VDISYS", "PEEK", "POKE", "DPEEK", "WPEEK",
            "MUL", "DIV", "MOD", "AND", "OR", "XOR", "NOT", "FN",
        }
    )
    return builtins, pft_names | sft_names


_BUILTIN_CALLS, _EXPR_FUNCS = _resource_tables()


def _split_lines(text: str) -> list[str]:
    cut = text.find("\x1a")
    if cut != -1:
        text = text[:cut]
    norm = text.replace("\r\n", "\n")
    lines = norm.split("\n")
    if norm.endswith("\n"):
        lines.pop()
    return lines


def _scan_symbols(lines: list[str]) -> tuple[set[str], set[str], set[str]]:
    procs: set[str] = set()
    funcs: set[str] = set()
    labels: set[str] = set()
    for line in lines:
        m = _PROC_RE.match(line)
        if m:
            procs.add(m.group(1).lower())
        m = re.match(r"^\s*>?\s*FUNCTION\s+([A-Za-z0-9_][A-Za-z0-9_.]*)", line, re.I)
        if m:
            funcs.add(m.group(1).lower())
        m = _LABEL_RE.match(line)
        if m:
            labels.add(m.group(1).lower())
        m = re.match(r"^\s*DEFFN\s+(\w+)", line, re.I)
        if m:
            funcs.add(m.group(1).lower())
    return procs, funcs, labels


def _body_after_label(line: str) -> str:
    m = _LABEL_RE.match(line)
    if m:
        return m.group(2).strip()
    return line.strip()


def _code_part(line: str) -> str:
    """Strip leading remark and trailing ' comment for lint checks."""
    body = _body_after_label(line)
    if body.startswith("'"):
        return ""
    if body.upper().startswith("REM"):
        return ""
    q = body.find("'")
    if q >= 0:
        body = body[:q].rstrip()
    return body


def _first_word(body: str) -> str | None:
    m = re.match(r"^([A-Za-z_@][\w.$%&#|!]*|~)", body)
    return m.group(1).upper() if m else None


def _is_statement_line(body: str) -> bool:
    if not body:
        return True
    if body.startswith(("'", "REM", "$", ".", "==>")):
        return True
    w = _first_word(body)
    if not w:
        return True
    if w in _STMT_FIRST:
        return True
    if w == "ON" and re.match(r"^ON\s+", body, re.I):
        return True
    if w == "ELSE" or body.upper().startswith("ELSE IF"):
        return True
    if body.upper().startswith("CASE "):
        return True
    if _ASSIGN_RE.match(body):
        return True
    if w == ">" and re.match(r"^>\s*PROCEDURE", body, re.I):
        return True
    return False


_EXPR_ONLY_PATTERNS = (
    re.compile(r"^\w[\w.$%#!&|]*\$\+", re.I),  # v$+MID$(...)
    re.compile(r"^\w[\w.$%#!&|]*\+\s*MID\s*\$", re.I),
    re.compile(r"^INKEY\s*\$\s*<>\s*[\"']", re.I),
)


def _check_expression_only(lineno: int, body: str, issues: list[LintIssue]) -> None:
    if _is_statement_line(body) or _ASSIGN_RE.search(body):
        return
    for pat in _EXPR_ONLY_PATTERNS:
        if pat.search(body):
            issues.append(
                LintIssue(
                    lineno,
                    "expr_only",
                    "line looks like a bare expression, not a statement (wrap in PRINT or assign to a variable)",
                    body,
                )
            )
            return


def _check_unknown_call(
    lineno: int,
    body: str,
    procs: set[str],
    funcs: set[str],
    issues: list[LintIssue],
) -> None:
    for m in _CALL_RE.finditer(body):
        name = m.group(1)
        key = name.upper()
        low = name.lower()
        if key in _EXPR_FUNCS or key in _BUILTIN_CALLS:
            continue
        if low in procs or low in funcs:
            continue
        if key in ("FN",):
            continue
        issues.append(
            LintIssue(lineno, "unknown_call", f"unknown function or call {name!r}", body)
        )
        return


def _check_block_balance(lines: list[str], issues: list[LintIssue]) -> None:
    stack: list[tuple[int, str, str]] = []
    for lineno, line in enumerate(lines, 1):
        body = _code_part(line)
        if not body:
            continue
        w = _first_word(body)
        if not w:
            continue
        wu = w.upper()
        if wu in _BLOCK_OPEN:
            expect = _BLOCK_OPEN[wu]
            if isinstance(expect, tuple):
                expect = expect[0]
            stack.append((lineno, wu, expect))
            continue
        if wu in _BLOCK_CLOSE or wu == "ENDWHILE":
            if not stack:
                issues.append(LintIssue(lineno, "unbalanced", f"unexpected {wu} with no open block", body))
                continue
            oline, op, expect = stack[-1]
            close_ok = {expect} if isinstance(expect, str) else set(expect)
            close_ok.add("ENDWHILE" if expect == "WEND" else "")
            if wu not in close_ok and not (op == "FUNCTION" and wu == "END"):
                issues.append(
                    LintIssue(
                        lineno,
                        "unbalanced",
                        f"{wu} does not match open {op} from line {oline}",
                        body,
                    )
                )
            else:
                stack.pop()
        elif wu == "ELSE" or body.upper().startswith("ELSE IF"):
            if not stack or stack[-1][1] != "IF":
                issues.append(LintIssue(lineno, "unbalanced", "ELSE/ELSEIF without matching IF", body))
        elif wu == "CASE":
            if not stack or stack[-1][1] != "SELECT":
                issues.append(LintIssue(lineno, "unbalanced", "CASE outside SELECT", body))
    for oline, op, _ in stack:
        issues.append(LintIssue(oline, "unbalanced", f"{op} block not closed before end of file", ""))


def lint_listing(text: str, *, strict: bool = True) -> list[LintIssue]:
    """Return lint issues for a listing. If strict, raises GfaLintError on first issue."""
    lines = _split_lines(text)
    procs, funcs, labels = _scan_symbols(lines)
    issues: list[LintIssue] = []

    for lineno, line in enumerate(lines, 1):
        if not line.strip():
            continue
        body = _body_after_label(line)
        code = _code_part(line)
        for pat, code_id, msg in _DECOMPILER_ARTIFACTS:
            if pat.search(body) or pat.search(code):
                issues.append(LintIssue(lineno, code_id, msg, line.strip()))
                break
        if not code:
            continue
        _check_expression_only(lineno, code, issues)
        if re.search(r"\b(?:CALL_\d+|CONSTR|PUSH|PXSTR)\s*\(", code, re.I):
            _check_unknown_call(lineno, code, procs, funcs, issues)

    _check_block_balance(lines, issues)

    _bare_proc_re = re.compile(r"^(CALL_\d+|[A-Za-z_][\w.]*)[ \t]+\S", re.I)
    for lineno, line in enumerate(lines, 1):
        code = _code_part(line)
        if not code or code.startswith("$"):
            continue
        if _is_statement_line(code) or _ASSIGN_RE.match(code):
            continue
        m = _bare_proc_re.match(code)
        if not m:
            continue
        name = m.group(1).lower()
        if not name.startswith("call_") and not name.upper().startswith("CALL_"):
            continue
        if name in procs or name in funcs or name in labels:
            continue
        issues.append(
            LintIssue(lineno, "unknown_proc", f"call to undefined procedure {name!r}", line.strip())
        )

    if strict and issues:
        raise GfaLintError(issues[0].format())
    return issues


def lint_file(path: Path, *, strict: bool = True) -> list[LintIssue]:
    text = path.read_text(encoding="latin1")
    return lint_listing(text, strict=strict)
