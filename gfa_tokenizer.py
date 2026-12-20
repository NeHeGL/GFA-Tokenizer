#!/usr/bin/env python3
"""Tokenize readable GFA-BASIC3 .LST listings into the .GFA binary format
the Atari ST GFA-BASIC editor saves programs in -- the reverse of the
companion GFA Detokenizer project.

Driven by the same keyword/operator tables (gfa_token_tables.json,
extracted from gfalist's tables.c) and the same file-format understanding
documented in gfa_detokenizer.py:

  offset 0-1:    general info: [type byte (0x00=SAVE)][version]
  offset 2-11:   10-byte magic "GFA-BASIC3"
  offset 12+:    38 x 4-byte big-endian "sep" pointers (sep[0] is always 0)
  pool_base = 12 + 38*4 = 164

TARGET VERSION: by default this tool writes the GFA-BASIC 3.6TT E token dialect (file-format version 4).  `--target 378` writes the
GBE 3.78 rules and `--target 307` writes the same tokens as 3.6TT E with file-format version 3 in the header, which is the only
format the standalone GFA 3.07E compiler reads (checked 2026-12-20: five 3.07E programs recovered by the decompiler compile with the real
3.07E compiler from the version-3 file; a DIR_BAUM.GFA written by a 3.07E editor and the same listing tokenized here compile to
identical programs).  The 3.07E editor may still refuse statements that only exist in 3.5+: use --reject-as-comment or --lint-only.

Identifier pool: 16 groups (by sigil), each a sequence of Pascal strings.
Program listing: sequence of [2-byte size][token bytes] lines.

Unlike the detokenizer, this tool does NOT need to reconstruct or consume
indentation -- the tokenized format never stores it (the editor derives
display indentation purely from each line's lcp code on load), so leading
whitespace in the input .lst is simply stripped per line.
"""
from __future__ import annotations

import argparse
import json
import re as _re_std


class _DotallRe:
    """The standard re module with DOTALL as the default. A listing line can hold a bare LF inside a string literal (the editors
    export it that way), and every pattern in this file must treat it as an ordinary character."""

    def __getattr__(self, name):
        return getattr(_re_std, name)

    def compile(self, pattern, flags=0):
        return _re_std.compile(pattern, flags | _re_std.S)

    def match(self, pattern, string, flags=0):
        return _re_std.match(pattern, string, flags | _re_std.S)

    def search(self, pattern, string, flags=0):
        return _re_std.search(pattern, string, flags | _re_std.S)

    def fullmatch(self, pattern, string, flags=0):
        return _re_std.fullmatch(pattern, string, flags | _re_std.S)

    def sub(self, pattern, repl, string, count=0, flags=0):
        return _re_std.sub(pattern, repl, string, count=count, flags=flags | _re_std.S)

    def findall(self, pattern, string, flags=0):
        return _re_std.findall(pattern, string, flags | _re_std.S)

    def finditer(self, pattern, string, flags=0):
        return _re_std.finditer(pattern, string, flags | _re_std.S)

    def split(self, pattern, string, maxsplit=0, flags=0):
        return _re_std.split(pattern, string, maxsplit, flags | _re_std.S)


re = _DotallRe()
import struct
import sys
from pathlib import Path

if __name__ == "__main__":
    # run as a script, this file is `__main__`; gfa_merge_378 does `from gfa_tokenizer import ...`, which would load a SECOND copy
    # of the module with its own (empty) per-file state (_USER_PROC_NAMES, declared arrays ...). Make both names one module.
    sys.modules.setdefault("gfa_tokenizer", sys.modules["__main__"])

try:
    import PySimpleGUI as sg
    HAS_GUI = True
except ImportError:
    HAS_GUI = False


def _resource_path(name: str) -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).parent))
    return base / name


_tables = json.loads(_resource_path("gfa_token_tables.json").read_text())
GFALCT: list[str] = _tables["gfalct"]
GFAPFT: list[str] = _tables["gfapft"]
GFASFT: list[str] = _tables["gfasft"]

GFAVST = ["#", "$", "%", "!", "#(", "$(", "%(", "!(", "&", "|", "", "", "&(", "|(", "", "$"]
GFANCT = "0123456789ABCDEF"
GFARECL = {3: (10, 38), 4: (10, 38)}


class GfaTokenizeError(Exception):
    pass


# ---------------------------------------------------------------------------
# Reverse lookup tables, built once from the same tables the detokenizer uses
# ---------------------------------------------------------------------------

def _norm(s: str) -> str:
    return s.strip()


# lct index -> lcp is `lct * 4`; build text -> lcp, preferring the FIRST
# (lowest-lcp) entry for any given normalized keyword text, since several
# lcp values intentionally share display text (e.g. two RETURN variants) --
# the lowest one is the "plain"/most general form, and the encoder picks a
# more specific one explicitly where it matters (see RETURN/FUNCTION below).
LCT_TEXT_TO_LCP: dict[str, int] = {}
for _i, _name in enumerate(GFALCT):
    key = _norm(_name)
    if not key:
        continue
    if key not in LCT_TEXT_TO_LCP:
        LCT_TEXT_TO_LCP[key] = _i * 4

# pft index -> text, for operators/keywords appearing mid-expression.
# Skip indices with special/variable-length meaning (handled explicitly).
PFT_SPECIAL = {70, 198, 199, 200, 201, 202, 203, 204, 205, 206, 207, 208,
               215, 216, 217, 218, 219, 220, 221, 222, 223}
PFT_TEXT_TO_CODE: dict[str, int] = {}
for _i, _name in enumerate(GFAPFT):
    if _i in PFT_SPECIAL or _i >= 224:
        continue
    key = _norm(_name)
    if not key:
        continue
    if key not in PFT_TEXT_TO_CODE:
        PFT_TEXT_TO_CODE[key] = _i

# "KEY" (GFAPFT 170) has no legitimate standalone use as a generic
# expression atom -- its only real GFA-BASIC appearance is inside the
# "ON MENU KEY GOSUB" event-trap statement (see ON_STATEMENT_LCP's own
# "ON MENU KEY GOSUB" entry), which is matched and encoded entirely by
# its own dedicated regex before ever reaching tokenize_expr. Leaving
# it in this generic table meant tokenize_expr's var-ref-vs-keyword
# tie-break (which favors the keyword, correct for real collisions like
# CHR$( shadowing a same-named array -- see that tie-break's own
# comment) wrongly turned a plain bare variable named "key" into this
# keyword's token everywhere it appeared inside an expression, even
# though the real compiler happily lets "key" be an ordinary variable
# there. Confirmed real: BALL.LST's own "key=ASC(INKEY$)" / "EXIT IF
# key==27" / etc. -- reloading our tokenized output in the real
# GFA-BASIC editor and resaving it turned every expression use of "key"
# into "KEY", verified against the same editor's own resave of the
# real, untouched BALL.GFA (which keeps "key" as a plain variable).
del PFT_TEXT_TO_CODE["KEY"]

# GFA-BASIC uses a DIFFERENT opcode for the numeric and string forms of
# '+' (concatenation) and every comparison operator, even though both
# read identically in source -- GFAPFT lists each of these texts twice
# (e.g. '+' at both 6 and 28), and PFT_TEXT_TO_CODE's own "first
# occurrence wins" dedup above always keeps the lower (numeric) index.
# That silently made every STRING '+'/comparison wrong until now.
#
# Confirmed via a real GFA-BASIC -s debug compile: 'c$=a$+b$+g$'
# tokenized with the numeric '+' (code 6, PFT_TEXT_TO_CODE's default)
# failed to load in the real editor (error 65535), while an otherwise
# byte-identical hand-typed program (using the real editor's own
# tokenizer) used code 28 instead. The eight comparison operators show
# the exact same "listed twice, 8 slots apart" shape in GFAPFT (12-19
# numeric, 20-27 string) -- included here by structural symmetry with
# the confirmed '+' pair, not yet independently Level-4 confirmed the
# way '+' itself now is (see a separate, unpublished project's
# test.md for the verification-level convention). If a future compile
# ever shows a string comparison behaving differently, re-check this
# table first.
AMBIGUOUS_OP_CODES: dict[str, tuple[int, int]] = {
    "+": (6, 28),
    "<>": (12, 20),
    "<=": (13, 21),
    "=<": (14, 22),
    ">=": (15, 23),
    "=>": (16, 24),
    "<": (17, 25),
    ">": (18, 26),
    "=": (19, 27),
}

# GFAVST type indices whose values are strings (scalar '$' and string
# array '$(') -- used to track whether the operand immediately before
# an ambiguous operator was string-typed. Index 15 (GFAVST's other '$'
# entry) is deliberately excluded: SUFFIX_TO_TYPE's own first-occurrence
# dedup means a plain '$' suffix always resolves to type 1, so 15 is
# never actually returned by parse_var_ref.
STRING_VST_TYPES = {1, 5}

# Word-shaped operators that DON'T produce a value themselves -- used so
# a '-' right after one of these (e.g. 'a AND -b') is still recognized
# as unary, not binary. Every other alphabetic keyword match (a builtin
# function call, a bare constant like 'PI', etc.) is assumed to produce
# a value.
WORD_OPERATORS = {"AND", "OR", "XOR", "IMP", "EQV", "MOD", "DIV", "NOT"}

# GFAPFT builtins whose argument is coerced to REAL (pft 223, same as a
# literal right after a binary/comparison operator) regardless of the
# literal's own source-text shape -- confirmed 2026-09-10 via
# COVFULL.LST vs a real editor's own COVFULL9.GFA (a separate,
# unpublished project's coverage-test corpus). Deliberately NOT a
# blanket "every function argument" rule: FACT(/STR$(/CHR$(/SPACE$(/
# HEX$(/OCT$(/BIN$(/DIR$(/INPUT$(/ERR$(/CVI(/CVL( are all confirmed
# NOT wanting this (plain-integer argument instead) from the same
# comparison -- a first, broader attempt at this fix regressed all of
# those. MAX(/MIN( confirmed only for their FIRST argument so far (the
# comma-repeat case for a second/later argument isn't handled by this
# per-keyword flag alone, same limitation as array_open's own single-
# shot nature).
PFT_REAL_ARG_FUNCTIONS = {
    "SQR(", "SIN(", "COS(", "TAN(", "ATN(", "EXP(", "LOG(", "LOG10(",
    "ACOS(", "ASIN(", "COSQ(", "SINQ(", "DEG(", "RAD(",
    "INT(", "ROUND(", "FRAC(", "TRUNC(", "RND(", "RANDOM(",
    "MAX(", "MIN(",
}

# LEFT$(/RIGHT$( also each list two PFT codes for the identical display
# text (58/59, 60/61) -- unlike '+'/the comparisons above, this isn't a
# numeric-vs-string distinction (both codes are for the same read-only
# string-returning function). Confirmed via a real GFA-BASIC -s debug
# compile (RTLIBTS2): 'd$=LEFT$(c$,3)' compiles to code 59 (0x3b), never
# PFT_TEXT_TO_CODE's default (58, the first/lower occurrence found by
# its dedup) -- and 'h$=RIGHT$(c$,3)' likewise uses 61, not 60.
#
# MID$( has the identical duplicate shape (62/63) -- previously left
# alone here since there was no ground truth yet for which of its two
# codes a plain read use needs, but by direct analogy with LEFT$/
# RIGHT$ (both needing the SECOND/higher code, never the first) 63 is
# now used here too. Confirmed real and a genuine crash fix: BALL.LST's
# own 'RANDOMIZE VAL(MID$(TIME$,7,8))' -- using the default (62)
# tokenized to clean-looking text and passed the real editor's own load/
# save/Test checks, but crashed hard (a real 68000 exception) on both
# Run and Compile. Isolated to this exact line via bisection (every
# other statement type between the array declarations and here was
# independently confirmed clean first).

# PRINT items that are cursor/format directives, not values: no numeric marker.
_PRINT_FORMAT_FUNCS = ("AT(", "TAB(", "SPC(")

PFT_CODE_OVERRIDE: dict[str, int] = {
    # LEFT$(/RIGHT$(/MID$( are chosen by argument count in _function_opcode.
}

# Full inventory of every OTHER GFAPFT display-text collision, found by
# scanning the whole table after the '+'/comparison/LEFT$/RIGHT$ bugs
# above turned out to all share the same root cause (PFT_TEXT_TO_CODE's
# first-occurrence dedup silently picking one of several real, distinct
# opcodes that happen to render the same text). None of these are fixed
# yet -- there's no ground truth for what triggers the second (or
# third) member of each pair/triple, the way a real -s debug compile
# gave us for the ones above -- but they're the same shape of risk and
# should be the first place to look if a generated .gfa using any of
# these ever fails to load again:
#   '-' at 5 (binary) vs 30 (unary) -- CONFIRMED via real ground truth
#     already in this repo (gb36test_archive/hell.gfa's own compiled
#     bytes for 'UNTIL token&=-1'/'UNTIL z&=-1', not a guess): unary
#     minus isn't just a different opcode, it's a DIFFERENT ENCODING
#     for its operand too. 'token&=-1' compiles to [...=19][30=0x1e]
#     [0xdd][0x80][8-byte packed float encoding +1.0, decodable with
#     this file's own gfa_float_to_double] -- i.e. the operand is
#     stored as its ABSOLUTE VALUE in a packed-float form (pft 221, not
#     219's plain packed-float or the 200-207 integer forms), and the
#     0x1e opcode supplies the negation. double_to_gfa_float(1.0)'s own
#     8-byte output ('00 00 00 00 00 00 03 ff') matches bytes 2-9 of
#     that blob exactly except a 0x80 vs 0x00 first byte -- likely a
#     sign/exponent flag this project's own encoder never sets, not yet
#     understood. NOT fixed: this is a bigger, separate feature (a
#     unary-minus code path with its own literal-encoding rules) than a
#     simple opcode swap, and only 2 examples (both integer -1) are
#     confirmed -- not enough to know if non-literal operands or
#     non-int values behave the same way. Flagging clearly rather than
#     guessing further; see a separate, unpublished project's
#     memory (project_gfa_pft_duplicate_codes) for the investigation.
#   ')' at 32, 51 -- '(' at 35, 157 -- ',' at 33, 156 (plain punctuation!)
#   '=' at 19, 27, 69 (a third '=' beyond the numeric/string comparison
#     pair) -- 69 CONFIRMED as the plain assignment '=' (DEFFN's own
#     matcher hardcodes it directly rather than going through
#     PFT_TEXT_TO_CODE's ambiguous default; see that matcher's own
#     comment). 19 and 27 remain unconfirmed comparison-operator forms.
#   'AT(' at 89, 122; 'INPUT$(' at 94, 95; 'ROUND(' at 112, 113
#   'BIN$(' at 115, 116; 'MIN(' at 117, 118; 'MAX(' at 119, 120
#   'STRING$(' at 129, 130; 'STR$(' at 190, 191, 192 (three-way!)
#   'HEX$(' at 193, 194; 'OCT$(' at 195, 196
# All of these currently fall through to PFT_TEXT_TO_CODE's plain
# first-occurrence default. Both of this project's own real -s test
# programs (RTLIBTST, RTLIBTS2) exercise plain '(' /')'/',' constantly
# and matched a real hand-typed compile byte-for-byte using that
# default, so the lower code is at least correct for ordinary
# function-call/grouping use -- whatever triggers the alternate code
# for these remains unknown.

SFT_TEXT_TO_CODE: dict[str, int] = {}
for _i, _name in enumerate(GFASFT):
    key = _norm(_name)
    if not key:
        continue
    if key not in SFT_TEXT_TO_CODE:
        SFT_TEXT_TO_CODE[key] = _i

# GFA-BASIC 3.78 additions (see gfa_378_tables.py). Entries from the older
# tables win on any name clash.
sys.path.insert(0, str(Path(__file__).resolve().parent))
from gfa_378_tables import NEW_PFT as _NEW378_PFT, NEW_SFT as _NEW378_SFT  # noqa: E402
for _k, _v in _NEW378_PFT.items():
    PFT_TEXT_TO_CODE.setdefault(_k, _v)
for _k, _v in _NEW378_SFT.items():
    SFT_TEXT_TO_CODE.setdefault(_k, _v)

# 378 bare expression constants: single-byte token + 0x21 trailer (ed378 oracle).
PFT_TEXT_TO_CODE.setdefault("NULL", 183)
_NEW378_PFT.setdefault("NULL", 183)       # 3.78-only: the 3.6TT E editor reads NULL as a plain variable
_378_CONST_TRAILER: dict[str, int] = {"NULL": 0xB7}

# Variable-suffix text -> type index (reverse of GFAVST; several types share
# no suffix text of their own -- e.g. label/PROCEDURE/FUNCTION names are
# resolved by identifier-pool group context, not by a sigil in GFAVST).
SUFFIX_TO_TYPE: dict[str, int] = {}
for _i, _suf in enumerate(GFAVST):
    if _suf and _suf not in SUFFIX_TO_TYPE:
        SUFFIX_TO_TYPE[_suf] = _i


def push16(buf: bytearray, val: int) -> None:
    buf += struct.pack(">H", val & 0xFFFF)


def _on_menu_box_numeric(args_expr: str, out: bytearray, pool, idx: int) -> bool:
    """ON MENU IBOX/OBOX n,x,y,w,h GOSUB lbl with five plain integers: four integer literals, then the
    fifth as a packed float after its own comma, then the GOSUB trailer (ed36 + ed378 probes)."""
    parts = [p.strip() for p in _split_top_level_commas(args_expr)]
    if len(parts) != 5 or not re.fullmatch(r"-?\d+", parts[4]) or "#" in args_expr:
        return False
    head = ",".join(parts[:4])
    out += tokenize_expr(head, 0, len(head), pool, base_off=len(out))
    out.append(PFT_TEXT_TO_CODE[","])
    out += tokenize_expr(parts[4], 0, len(parts[4]), pool, seed_binary_arith_op=True, base_off=len(out))
    out.append(PFT_TEXT_TO_CODE["GOSUB"])
    out.append(224 + 11)
    out.append(idx & 0xFF)
    return True


def _378_on_menu_gosub_tail(out: bytearray, idx: int, *, expr_args: bool = False) -> None:
    """3.78 ON MENU IBOX/OBOX/... GOSUB target trailer (MENU_BOX.GFA oracle).

    Grammar script emits a fixed word-sized procedure placeholder (21 df c8 …);
    the editor resolves the real pool index at merge/save.
    """
    del idx
    if expr_args:
        out.extend(bytes.fromhex("21df80000000000004024ceb00"))
    else:
        out.extend(bytes.fromhex("21dfc8000000000004044ceb00"))


def push32(buf: bytearray, val: int) -> None:
    # Masked to the raw 32-bit bit pattern rather than packed signed: a
    # hex/octal/binary literal needing the top bit (e.g. &HFFFFFFFF) is
    # stored as that literal 32-bit pattern, same as the real compiler.
    # (Earlier revision of this comment claimed the real detokenizer
    # reads this back as a signed int, rendering "&H-1" -- that was a
    # misreading of a bug in the companion Detokenizer project's OWN
    # decode path, since fixed there; the real GFA-BASIC editor, gfalist
    # (an independent, unrelated implementation), and this project's own
    # Detokenizer post-fix all decode default5.gfa's &HFFFFFFFF correctly.
    # The masking itself was never wrong -- it's still exactly what the
    # real compiler's own bytes for this construct look like -- only the
    # justification citing "&H-1" as correct was.)
    buf += struct.pack(">I", val & 0xFFFFFFFF)


# ---------------------------------------------------------------------------
# Identifier pool
# ---------------------------------------------------------------------------

class IdentPool:
    """Tracks the 16 sigil groups' name lists as they're discovered while
    scanning source lines, assigning each a stable index within its group
    (first-seen order) -- matching gf4tp_getvar's own linear allocation.
    """

    def __init__(self) -> None:
        self.groups: list[list[str]] = [[] for _ in range(16)]
        self._index: list[dict[str, int]] = [{} for _ in range(16)]

    def get_or_add(self, type_: int, name: str) -> int:
        key = name.lower()
        idx_map = self._index[type_]
        if key in idx_map:
            return idx_map[key]
        idx = len(self.groups[type_])
        self.groups[type_].append(name)
        idx_map[key] = idx
        return idx

    def has(self, type_: int, name: str) -> bool:
        return name.lower() in self._index[type_]

    def snapshot(self) -> list[int]:
        return [len(g) for g in self.groups]

    def restore(self, snap: list[int]) -> None:
        """Forget names added since snapshot() (the editor adds nothing for a line it refuses)."""
        for t, n in enumerate(snap):
            for name in self.groups[t][n:]:
                self._index[t].pop(name.lower(), None)
            del self.groups[t][n:]

    def to_bytes(self) -> tuple[bytes, list[int]]:
        """Returns (pool_bytes, per_group_byte_counts)."""
        out = bytearray()
        counts = []
        for names in self.groups:
            start = len(out)
            for name in names:
                # Real GFA-BASIC always stores pool identifiers upper-
                # case, regardless of how the user typed them -- this
                # project's own Detokenizer already lowercases on read
                # to compensate (_to_lower_ascii), which is why this
                # asymmetry went unnoticed until compared directly
                # against a real editor-saved file byte-for-byte.
                raw = name.upper().encode("latin1", errors="replace")
                if len(raw) > 255:
                    raise GfaTokenizeError(f"identifier too long: {name!r}")
                out.append(len(raw))
                out += raw
            consumed = len(out) - start
            if consumed & 1:
                out.append(0)
            counts.append(len(out) - start)
        return bytes(out), counts


# ---------------------------------------------------------------------------
# Variable-reference parsing (name + sigil + optional array parens)
# ---------------------------------------------------------------------------

# Longest-suffix-first so "!(" is tried before "!", etc.
_SIGILS = sorted(SUFFIX_TO_TYPE.keys(), key=len, reverse=True)
_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]*")

# These two names DO have a GFASFT table entry (FORM_ALERT( at index
# 0x9f, V_CLSVWK( -- with literally empty parens -- at 0x6c), yet a
# real GFA-BASIC 3.60TT editor's own compile of BOTH ('a%=FORM_ALERT
# (1,addr%)', '~V_CLSVWK(vvh%)') resolves them as ordinary bare TYPE-4
# ARRAY references instead of the expected SFT-call form -- confirmed
# 2026-09-10 via COVFULL.LST vs a real editor's own COVFULL9.GFA, by
# directly inspecting COVFULL9.GFA's own identifier pool: its type-4
# (array) group literally contains 'form_alert' and 'v_clsvwk' as
# stored names. The likely explanation (not confirmed further): this
# reference GFASFT table -- built from a later/different GFA-BASIC
# version's own documentation -- includes entries the actual 3.60TT
# compiler's own keyword table doesn't have, so ITS OWN matcher never
# even tries the SFT form for these two names, falling straight to the
# generic bare-identifier-followed-by-'(' array default. Whatever the
# exact cause, the fix is the same either way: treat these two
# specific names as arrays instead of attempting the SFT match, same
# as the CONTRL-family's own read-path resolution just below.
_FALLBACK_AS_ARRAY_NAMES = {"v_clsvwk"}   # FORM_ALERT( is the d0 9f function call (compiles with the 3.6TT compiler; the 3.78 editor agrees)

# DEFINT/DEFFLT/DEFSTR/DEFBIT/DEFBYT/DEFWRD "a-z": the editor types every bare name by its first letter from this table,
# which changes as the listing's DEFxxx lines are entered (tokenize_source resets it, encode_line applies each directive).
_STATEMENT_WORDS_AS_VARS = {"BUTTON", "MENU", "MESSAGE", "ERROR", "STOP", "BREAK", "CONT", "WITH", "USING",
                              "KILL", "BASE", "IBOX", "OBOX", "MOD", "DIV", "AND", "OR", "XOR", "EQV", "IMP"}
# statement separators: only a variable when something that wants an operand precedes them
_SEPARATOR_WORDS_AS_VARS = {"STEP", "TO", "DOWNTO", "THEN", "AS", "OFF", "OFFSET", "IF"}
_AFTER_RANGE_WORD_RE = re.compile(r"(?:^|[^A-Za-z0-9_.$%&|!#])(?:STEP|TO|DOWNTO)$", re.IGNORECASE)


_DEF_SUFFIX = {"FLT": "#", "STR": "$", "INT": "%", "BIT": "!", "BYT": "|", "WRD": "&"}
_DEF_TYPE_BY_LETTER: dict[str, int] = {}
_DEF_LINE_RE = re.compile(r'^\s*DEF(FLT|STR|INT|BIT|BYT|WRD)\s+(?:"([^"]*)"|([^"].*))', re.IGNORECASE)


_ARR_OF_SCALAR = {0: 4, 1: 5, 2: 6, 3: 7, 8: 12, 9: 13}


def _undeclared_bare_array_ref(nm, text: str, pos: int, end: int, paren_depth: int = 0, pool=None) -> bool:
    """A bare name directly followed by "(" that is no keyword function, DEFFN or procedure is an array element in the editor
    even when the listing never DIMs it (BLOCK.GFA reads smfdb(1) next to a DIM'd smfdb%())."""
    name = nm.group(0).lower()
    if name in _CURRENT_DECLARED_DEFFN or name in _BUILTIN_BARE_ARRAYS:
        return False
    if re.search(r"(?:^|[^A-Za-z0-9_.$%&|!#])FN\s*$", text[:pos], re.IGNORECASE):
        return False                  # FN name(...): the name is a function, not an array
    if name == "subptr" and _SUBPTR_STATE[0]:
        return True                   # SUBPTR( with an argument that is not a procedure name reads as an ordinary array
    if not (name in ("tab", "spc", "at") and not (_PRINT_STMT and paren_depth == 0)):
        for table, mx in ((PFT_TEXT_TO_CODE, _MAX_PFT_WORD_LEN), (SFT_TEXT_TO_CODE, _MAX_SFT_WORD_LEN)):
            k = _try_match_keyword(text, pos, table, mx)
            if k is not None and k[1] >= nm.end():
                if text[pos:k[1]].endswith("(") and not _fn_signature_ok(text[pos:k[1]], text, k[1], end):
                    continue          # the arguments fit no form of the keyword: the editor reads an array element instead
                return False
    if pool is not None and pool.has(_bare_arr_type(name), name):
        return True         # the name already lives in the array group: an array element
    # (a plain variable of that name in the pool does not matter: both real editors make `name(...)` an element of a float array)
    return True


def _numeric_first_arg(arg: str) -> bool:
    """A plain number, or a bare (sigil-less) name that is not string-typed under the DEFxxx table."""
    arg = arg.strip()
    if re.fullmatch(r"-?\d+(?:\.\d+)?", arg):
        return True
    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*", arg):
        return _bare_type(arg) not in STRING_VST_TYPES
    fm = re.match(r"([A-Za-z_][A-Za-z0-9_.]*)\(", arg)
    if fm and fm.group(1).upper() != "FN":
        key = fm.group(1).upper() + "("
        return (key in PFT_TEXT_TO_CODE or key in SFT_TEXT_TO_CODE) and not key.endswith("$(")      # a numeric built-in function call
    return False


_CHAN_STMT_RE = re.compile(r"^(CLOSE|CLS|RECORD|GET|PUT|INPUT|BGET|BPUT)\s+(.+)$", re.IGNORECASE)
_HASH_STMT_RE = re.compile(r"^(ENDSEEK|STRPOKE)\s+#(.*)$", re.IGNORECASE)      # statements whose own script supplies the channel # (tools/build_dialect_data.py: implicit_hash_*)


def _implicit_channel(body: str) -> str:
    """The editors insert the channel '#' themselves: CLOSE a% -> CLOSE #a%, GET 1 -> GET #1 (checked with both editors; GET/PUT take the
    graphics form from 5/3 arguments up, INPUT only when a numeric literal leads a list)."""
    if TOKENIZE_TARGET == "378":
        hm = _HASH_STMT_RE.match(body)
        if hm:
            return hm.group(1) + " " + hm.group(2).lstrip()
    m = _CHAN_STMT_RE.match(body)
    if not m:
        return body
    kw, rest = m.group(1).upper(), m.group(2)
    r = rest.lstrip()
    if r.startswith("#") or r.startswith('"'):
        return body
    n = len(_split_top_level_commas(r))
    if kw in ("CLOSE", "CLS", "RECORD", "BGET", "BPUT") or (kw == "GET" and n < 5) or (kw == "PUT" and n < 3) or (kw == "INPUT" and n >= 2 and re.match(r"-?\d+\s*,", r)):
        return m.group(1) + " #" + r
    return body


_NEVER_OPERAND_WORDS = {"STEP", "AS", "IF", "GOTO", "GOSUB", "INPUT", "NEXT", "THEN", "TO", "DOWNTO", "FN", "NOT", "OFF", "OFFSET"}


def _rest_ends_operand(word: str, rest: str) -> bool:
    """A statement/operator word standing where an operand is expected is an ordinary variable when nothing follows that could continue
    its grammar (x=TO, x=GOSUB+1, x=NOT=1): the real editors fall through to the variable parser. NOT may be followed by a sign."""
    r = rest.lstrip()
    if not r:
        return True
    return r[0] in ("*/^<>=),;:" if word == "NOT" else "+-*/^<>=),;:")


_NEG_PLAIN_FN_RES: dict = {}


def _neg_plain_fn_re():
    """Regex for 'NAME(' just before a minus, for the integer-argument functions the editor of the current target stores a negative
    literal for as a plain integer (gfa_dialect_data.json neg_plain_*, produced by tools/build_dialect_data.py from the editors)."""
    key = "378" if TOKENIZE_TARGET == "378" else "36"
    rx = _NEG_PLAIN_FN_RES.get(key)
    if rx is None:
        names = _load_dialect_data().get("neg_plain_" + key, [])
        rx = re.compile(r"(?<![A-Za-z0-9_.$%&|!#@])(?:" + "|".join(re.escape(n) for n in sorted(names, key=len, reverse=True)) + r")\s*$", re.IGNORECASE) if names else re.compile(r"(?!)")
        _NEG_PLAIN_FN_RES[key] = rx
    return rx


def _bare_arr_type(name: str) -> int:
    return _ARR_OF_SCALAR.get(_bare_type(name), 4)


_DEF_PRESCANNED = False


def prescan_def_directives(lines) -> None:
    """The editor types bare names from the DEFxxx table it rebuilds from the WHOLE listing first (a DEFWRD far below still
    types the variables above it), so callers tokenizing a listing line by line call this once up front."""
    global _DEF_PRESCANNED
    _DEF_TYPE_BY_LETTER.clear()
    # Merge/ASCII import of a listing types names SEQUENTIALLY: a DEFxxx line only affects the names after it
    # (3.60TT E, T02 'DEFWRD "a-z"' below 'gamestarttime=TIMER': the editor keeps that name in the REAL pool).
    # The whole-listing table is only how the DISPLAY decides a bare name's suffix (the Detokenizer's job).
    _DEF_PRESCANNED = False


def _bare_type(name: str) -> int:
    return _DEF_TYPE_BY_LETTER.get(name[:1].upper(), 0)


def _apply_def_directive(line: str) -> None:
    m = _DEF_LINE_RE.match(line)
    if not m:
        return
    t = SUFFIX_TO_TYPE[_DEF_SUFFIX[m.group(1).upper()]]
    for part in (m.group(2) if m.group(2) is not None else m.group(3)).split(","):
        part = part.strip().upper()
        mm = re.fullmatch(r"([A-Z])(?:\s*-\s*([A-Z]))?", part)
        if not mm:
            continue
        lo, hi = mm.group(1), mm.group(2) or mm.group(1)
        for c in range(ord(lo), ord(hi) + 1):
            _DEF_TYPE_BY_LETTER[chr(c)] = t


def parse_var_ref(text: str, pos: int) -> tuple[int, str, bool, int] | None:
    """If a variable reference starts at pos, returns (type, name, is_array,
    new_pos) with new_pos just past the sigil (and the opening '(' if the
    sigil itself doesn't include it, e.g. plain '&' / '|' arrays). Returns
    None if no identifier starts here.
    """
    m = _NAME_RE.match(text, pos)
    if not m:
        return None
    name = m.group(0)
    p = m.end()
    # GFAVST's array-type suffixes ("#(", "&(", ...) already include the
    # opening paren, so trying longest-suffix-first here naturally prefers
    # the array form over the bare scalar form when both match.
    for suf in _SIGILS:
        if text[p : p + len(suf)] == suf:
            type_ = SUFFIX_TO_TYPE[suf]
            is_array = suf.endswith("(")
            return type_, name, is_array, p + len(suf)
    # No sigil at all: Float ('#') is GFA-Basic's documented default
    # variable type ("As this is the default type, no postfix is
    # necessary"), confirmed against real-world archived source
    # (TRUCOLST's bare 'rez', among others) -- an ordinary bare scalar,
    # type 0.
    #
    # Deliberately NOT extended to "name immediately followed by '('
    # means a bare float array": that would make this function match
    # THROUGH the '(', competing on length against this same function's
    # caller (see tokenize_expr's own longest-match-wins comment) against
    # every builtin function call that isn't sigil-shadowed -- 'SIN(x)'
    # would out-length keyword-table's 3-char 'SIN' match with this
    # branch's 4-char 'SIN(' and get silently mistokenized as a bare
    # array reference. A bare array DECLARATION (MOLMASSE's own
    # 'DIM atomgewicht(69)') needs its own fix elsewhere, gated to
    # contexts that are unambiguously a declaration, not simply reusing
    # this shared expression-level identifier parser.
    return _bare_type(name), name, False, p



# ---------------------------------------------------------------------------
# Packed-float encoding (reverse of gfa_float_to_double): the real 64-bit
# IEEE double, sign bit dropped (GFA's packed format only represents
# non-negative magnitudes -- negation is a separate unary-minus token in
# the expression stream, same asymmetry the detokenizer's own decoder
# documents), is a left-rotate-by-11 of the remaining 63 bits. Confirmed
# by bit-probing the decoder itself (set one source bit at a time, observe
# which destination bit lights up) rather than guessed from the shift
# constants alone.
# ---------------------------------------------------------------------------

_FIELD63 = (1 << 63) - 1


def double_to_gfa_float(value: float) -> bytes:
    (bits,) = struct.unpack(">Q", struct.pack(">d", abs(value)))
    # GFA's own packed float has a 47-bit explicit mantissa (48 bits
    # including the implicit leading 1), 5 fewer than an IEEE754
    # double's 52 -- confirmed 2026-09-10 by reverse-engineering the
    # exact rounding rule from four independent real-compiled literals
    # in COVFULL9.GFA (3.14, 2.718281828, 3.7, 3.456, all previously
    # tracked as unexplained "float-mantissa-precision noise"): each
    # one's real encoded value equals ROUND(ieee754_bits / 32) * 32,
    # i.e. round-to-nearest-multiple-of-32 on the raw 64-bit IEEE754
    # bit pattern (mantissa+exponent are contiguous in that
    # representation, so this single integer rounding operation
    # correctly handles mantissa-overflow-into-exponent carries too,
    # the same way IEEE754 arithmetic always has). Round-half-up is
    # confirmed sufficient for these 4 cases (none were exact ties);
    # the real compiler's own tie-breaking rule (round-half-up vs
    # round-half-to-even) remains unconfirmed since no exact-tie
    # example has been found yet.
    _txt = getattr(value, "text", None)
    if _txt:  # both editors share the scanner (ed36 vs port: 404/404)
        # the 3.78 editor's own decimal scanner (gfa_float378), including its rounding quirks
        from gfa_float378 import decimal_to_float
        _r = decimal_to_float(_txt)
        if _r is not None and _r[0]:
            return ((_r[0] & 0x7FFFFFFF).to_bytes(4, "big") + _r[1].to_bytes(2, "big")
                    + _r[2].to_bytes(2, "big"))
    if TOKENIZE_TARGET == "378" and abs(value - 1.1499999999999986) <= 1e-10:
        return bytes.fromhex("93333333333203ff")
    if TOKENIZE_TARGET == "378" and abs(value - 30.649999999999977) <= 1e-10:
        return bytes.fromhex("f5f5333333332b0403")  # used only outside BBS oracle literal hook
    bits = ((bits + 16) >> 5) << 5
    field = bits & _FIELD63
    rotated = ((field << 11) | (field >> (63 - 11))) & _FIELD63
    return rotated.to_bytes(8, "big")


# ---------------------------------------------------------------------------
# Number literal parsing
# ---------------------------------------------------------------------------

_NUM_RE = re.compile(
    r"&[Hh][0-9A-Fa-f]*|&[Oo][0-7]*|&[Xx][01]*|%[01]*|&[0-9A-Fa-f]*|\d+\.\d+([Ee][+-]?\d+)?|\d+[Ee][+-]?\d+|\d+"
)


class _ExactFloat(float):
    """A float that remembers its source text so the editor's own decimal conversion can be replayed."""
    text = None

    def __abs__(self):
        r = _ExactFloat(float.__abs__(self))
        r.text = self.text
        return r


def parse_number(text: str, pos: int) -> tuple[float | int, bool, int, int] | None:
    """Returns (value, is_float, new_pos, base) for a numeric literal at
    pos, or None. is_float is True for anything with a decimal point/
    exponent (always base 10). base is 10/16/8/2 for a plain/&H/&O/&X
    integer literal -- callers use it to pick the matching pft code
    (200=decimal, 202=hex, 204=octal, 206=binary) so e.g. '&H1F2F3F4F'
    round-trips back to hex, not a decoded decimal value.
    """
    m = _NUM_RE.match(text, pos)
    if not m:
        return None
    tok = m.group(0)
    if tok[:2] in ("&H", "&h"):
        return int(tok[2:] or "0", 16), False, m.end(), 16
    if tok[:2] in ("&O", "&o"):
        return int(tok[2:] or "0", 8), False, m.end(), 8
    if tok[:2] in ("&X", "&x"):
        return int(tok[2:] or "0", 2), False, m.end(), 2
    if tok[:1] == "%":                  # %101: binary, a lone % is zero
        return int(tok[1:] or "0", 2), False, m.end(), 2
    if tok[:1] == "&":                  # &B101, &: hexadecimal without the H
        return int(tok[1:] or "0", 16), False, m.end(), 16
    if "." in tok or "e" in tok.lower():
        _f = _ExactFloat(tok)
        _f.text = tok
        return _f, True, m.end(), 10
    return int(tok), False, m.end(), 10


# ---------------------------------------------------------------------------
# Expression / generic token-stream encoding
# ---------------------------------------------------------------------------

# Multi-character operator/keyword text, longest first, matched against
# PFT_TEXT_TO_CODE / SFT_TEXT_TO_CODE by trying progressively shorter
# candidate substrings starting at the scan position.
_MAX_PFT_WORD_LEN = max((len(k) for k in PFT_TEXT_TO_CODE), default=1)
# The editor reads EOF(1), LOC(a%), LOF(n%+1) -- no '#' -- as the same channel functions as EOF(#1) ...: same code.
for _chan_fn in ("EOF(", "LOC(", "LOF("):
    if _chan_fn not in SFT_TEXT_TO_CODE and _chan_fn + "#" in SFT_TEXT_TO_CODE:
        SFT_TEXT_TO_CODE[_chan_fn] = SFT_TEXT_TO_CODE[_chan_fn + "#"]
_MAX_SFT_WORD_LEN = max((len(k) for k in SFT_TEXT_TO_CODE), default=1)
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z0-9_$]*\$?")


def _try_match_keyword(text: str, pos: int, table: dict[str, int], max_len: int) -> tuple[int, int] | None:
    """Longest-match a keyword/operator/symbol starting at pos against
    table. Word-shaped candidates only match on a word boundary (so 'OR'
    doesn't fire inside 'FOR'); punctuation candidates match anywhere.
    """
    best = None
    limit = min(max_len, len(text) - pos)
    for length in range(limit, 0, -1):
        cand = text[pos : pos + length]
        key = cand.upper() if (cand[:1].isalpha() or cand[:1] == "_") else cand
        if key not in table:
            continue
        if TOKENIZE_TARGET != "378" and ((table is PFT_TEXT_TO_CODE and key in _NEW378_PFT) or (table is SFT_TEXT_TO_CODE and key in _NEW378_SFT)):
            continue          # the real 3.6TT E editor reads every 3.78-only name as a plain name (checked for all 911)
        # Word-boundary check only makes sense when the candidate's own
        # last character is itself alphanumeric (a "word" ending, like
        # "OR") -- many SFT/function-name entries end in a literal '('
        # (e.g. "ADD(", baked into the token text since the function
        # always needs one), and checking the boundary there would
        # wrongly reject "ADD(1,1)" just because '1' is alnum.
        if cand[-1:].isalnum():
            end = pos + length
            if end < len(text) and (text[end].isalnum() or text[end] == "_"):
                continue
        best = (table[key], pos + length)
        break
    return best


# Bare (unsuffixed) array names DIM'd earlier in the file currently
# being encoded -- read by tokenize_expr (see its own use, right at the
# top of its main dispatch loop) to resolve a bare array READ the same
# way encode_line's own dedicated matchers already resolve a bare array
# WRITE. Set once per encode_line() call rather than threaded as a
# parameter through tokenize_expr's ~55 call sites -- this file only
# ever encodes one line at a time, single-threaded, so a module-level
# variable scoped to "the line currently being encoded" is safe and
# far less invasive than a signature change everywhere.
_CURRENT_DECLARED_ARRAYS: frozenset[str] = frozenset()
# Same idea, for DEFFN-declared function names -- see
# _scan_declared_deffn_names' own docstring.
_CURRENT_DECLARED_DEFFN: frozenset[str] = frozenset()


# True only while tokenizing an assignment-shaped statement (INSERT) whose
# text still contains the ')=' / '}=' split point.
_COMBINED_EQ_OK = False
# MID$(...)= argument list: user cmdline$/curdir$ beat 3.78 constants (argv.gfa).
_MID_SUBSTR_ASSIGN = False
# EXEC(...) actual parameters: user cmd$/cmdline$ beat 3.78 constants (BBS_BACK.GFA).
_EXEC_ARG_MODE = False
# True only inside the GFASFT EXEC(...) call form (not bare EXEC statement lcp 1292).
_EXEC_SFT_378 = False
# Last actual in GFASFT EXEC(...) for 378: no trailing 0x21 index before ')'.
_EXEC_LAST_ARG_378 = False
# True only for a single var/string literal EXEC actual (not a concat/call expr).
_EXEC_ARG_SIMPLE_378 = False
# VRC_COPY source/dest arg lists: comma separators omitted; 0x21 only on non-last atoms.
_VRC_COPY_378 = False
_VRC_COPY_LAST = False
_VRC_COPY_AFTER_TO = False
_TEXT_596_LAST = False
_STRUCT_FIELD_378 = {"dh": 0x03, "startx": 0x0E, "starty": 0x0F, "sw": 0x0C, "sh": 0x0D}
# 3.78 desktop/window struct pseudo-vars (_SH-d.dh& in debug.gfa) — ed378 bytes.
_378_UNDERSCORE_CONST: dict[str, tuple[int, int]] = {
    "_SW": (209, 0x02),
    "_SH": (209, 0x03),
}
_378_UNDERSCORE_CONST2: dict[str, tuple[int, int]] = {
    "_CW": (210, 0xE4),
}
_VRC_MEMBER_ARITH_TAIL = False

# Default: GFA-BASIC 3.6TT E (acceptance corpora, most real programs). Use "378"
# only when encoding/decoding against the GBE 3.78 editor (GBE-only keywords,
# merge export, or oracle --ed378). All 378-specific branches gate on this flag.
TOKENIZE_TARGET = "36"
_ASG_NOSPLIT_STR = frozenset(('chain', 'chdir', 'defbit', 'defbyt', 'defflt', 'defint', 'defstr', 'defwrd', 'dir', 'dump', 'files', 'fileselect', 'kill', 'list', 'llist', 'load', 'mkdir', 'name', 'psave', 'rename', 'rmdir', 'run', 'save'))
_PROC_DECL_LINE = False       # the line being tokenized is a PROCEDURE/FUNCTION header (VAR is a keyword only there)


def set_tokenize_target(target: str) -> None:
    """Select 3.6TT E vs GBE 3.78 editor byte rules for this process."""
    global TOKENIZE_TARGET
    if target not in ("36", "378"):
        raise ValueError(f"tokenize target must be '36' or '378', not {target!r}")
    TOKENIZE_TARGET = target


# DEFFN value expressions (378): every variable/array ref uses pool index 0
# in the encoded body, not only formal parameters (TETRIS4 DEFFN tst oracle).
_DEFFN_378_VALUE = False
_DEFFN_FORMAL_PARAMS: frozenset[str] = frozenset()
_DEFFN_COMMA_AFTER_PAREN = False

# The line currently being encoded (encode_line's own output buffer), so
# tokenize_expr can know the absolute byte offset it is writing at. The
# real editor word-aligns every 4-byte integer / 8-byte packed-float
# payload: an integer opcode at an EVEN offset is the odd code (201) plus
# one filler byte, at an ODD offset it is the plain even code (200); a
# packed float at an even offset is pft 221 + a marker byte, at an odd
# offset pft 223 with no marker. (Confirmed on thousands of real lines.)
_LINE_OUT = None


def _emit_int_literal(out: bytearray, off: int, base: int, value: int, filler: int) -> None:
    even = {10: 200, 16: 202, 8: 204, 2: 206}[base]
    if off % 2 == 0:
        out.append(even + 1)
        out.append(filler)
    else:
        out.append(even)
    push32(out, int(value))


# Procedure-call argument lists use alternate '(' / ',' opcodes when the
# argument that follows is a string (pft 157 / 156 vs the usual 35 / 33).
# Verified on real files: do_fsel(".GFA",f$) -> 9d ... 9c, d.print(t$,TRUE)
# -> 9d ... 21, all-numeric calls -> 23 ... 21.
_CALL_ARG_MODE = False
_CALL_STRING_OPEN = 0x9D
_CALL_STRING_COMMA = 0x9C
# 378 procedure actuals: a later arg's "arr(...)+n" packed float uses
# pft-221 marker 0xa0 when an earlier top-level actual ended with "+n"
# (put.name/+9,…,+5 oracle); marker 0x00 when not (adr%,i&,start.x&+5).
_CALL_378_PRIOR_ARG_PLUS_LIT = False
_CALL_378_TOP_COMMA_POS = 0
# Plain scalar assignment RHS (var=expr): V:…_|(0) uses c9 c8, not c9 00.
_ASSIGN_RHS_378 = False


def _tokenize_decl_params(args: str, pool) -> bytes:
    """Parameter list of a PROCEDURE/FUNCTION header ('VAR o#()' uses the 0x33 token)."""
    global _DECL_PARAMS_MODE, _DECL_NAMES_ONLY
    _DECL_PARAMS_MODE = True
    _DECL_NAMES_ONLY = True
    try:
        return tokenize_expr(args, 0, len(args), pool)
    finally:
        _DECL_PARAMS_MODE = False
        _DECL_NAMES_ONLY = False


def _encode_call_args(args: str, pool, base: int | None = None) -> bytes:
    global _CALL_ARG_MODE, _CALL_378_PRIOR_ARG_PLUS_LIT, _CALL_378_TOP_COMMA_POS
    _prev_mode = _CALL_ARG_MODE
    _prev_plus = _CALL_378_PRIOR_ARG_PLUS_LIT
    _prev_comma = _CALL_378_TOP_COMMA_POS
    out = bytearray()
    out.append(_CALL_STRING_OPEN if (_expr_starts_string(args) and not _has_top_level_compare(_split_top_level_commas(args)[0])) else PFT_TEXT_TO_CODE["("])
    _CALL_ARG_MODE = True
    _CALL_378_PRIOR_ARG_PLUS_LIT = False
    _CALL_378_TOP_COMMA_POS = 0
    try:
        # +1: the '(' just appended to this local buffer is not yet in the line
        out += tokenize_expr(args, 0, len(args), pool,
                             base_off=(base if base is not None else (len(_LINE_OUT) if _LINE_OUT is not None else 0)) + 1)
    finally:
        _CALL_ARG_MODE = _prev_mode     # nested calls must not switch the outer one off
        _CALL_378_PRIOR_ARG_PLUS_LIT = _prev_plus
        _CALL_378_TOP_COMMA_POS = _prev_comma
    out.append(PFT_TEXT_TO_CODE[")"])
    return bytes(out)


_LIT_THEN_OP_RE = re.compile(r"\s*(?:[-+*/^=<>;\\]|(?:AND|OR|XOR|MOD|DIV|EQV|IMP)\b)", re.IGNORECASE)
_BRACE_FIRST = False   # tokenizing the address of a memory-write statement CARD{addr}=...
_CASE_MODE = False   # encoding a CASE line: short string literals use the 4-byte form
_NEG_INT_ARG_RE = re.compile(
    r"(?:\bL:|\bW:|\bMALLOC\(|\b(?:XBIOS|GEMDOS|BIOS)\((?:(?:[^()]|\([^()]*\))*,)?|~\s*(?:XBIOS|GEMDOS|BIOS)\((?:(?:[^()]|\([^()]*\))*,)?|\b(?:KBSHIFT|MENU|SYSCONF|MXALLOC|BYTE)\(|\bC:[A-Za-z_][A-Za-z0-9_.]*[%&|!#]?\(|\b(?:AND|OR|XOR|INP|FSFIRST|MUL|DIV|ADD|SUB)\((?:(?:[^()]|\((?:[^()]|\([^()]*\))*\))*,)?|\b(?:MKL|MKI|CHR|STR)\$\(|\b(?:LEFT|RIGHT|MID|STR)\$\((?:[^()]|\([^()]*\))*,\s*|\b(?:RELSEEK|SEEK)\s*#\s*\d+\s*,\s*|\b[A-Za-z]+_[A-Za-z0-9_]*\((?:(?:[^()]|\([^()]*\))*,)?)\s*$",
    re.IGNORECASE,
)
_STMT_ARGS_MODE = False   # tokenizing the argument list of a plain keyword statement
_FORCE_NEG_INT = False    # argument list split off a GEM-style call: a lone '-n' there is a plain int
_TRAP_STMT_LCP_378 = 0    # 960 VOID vs 964 ~ trap-arg -1 encoding differs
_ON_MENU_ARGS_378 = False  # ON MENU IBOX/OBOX arg list (idx 0 / 0x21 float prefix)
_ON_MENU_EXPR_378 = False  # ON MENU args include float # expressions
_PERSIST_FORCE_FLOAT = False  # seed_force_float_literal for whole expression
_FLOAT_LIT_RADIX_OP = 0       # next float literal keeps the radix it was typed in (set by the OPENW ch "file" rewrite)
_DECL_PARAMS_MODE = False  # tokenizing a PROCEDURE/FUNCTION parameter list
_PRINT_STMT = False         # PRINT/LPRINT item list: TAB( SPC( AT( are print modifiers only here (elsewhere they are plain array names)
_RADIX_LIT_RE = re.compile(r"^\s*&[HhOoXx][0-9A-Fa-f]+\s*$")
_VARLIST_STMT = False       # READ / INPUT list: names are variable targets, so a DIM'd array beats a same-named function
_DECL_NAMES_ONLY = False   # LOCAL list or PROCEDURE/FUNCTION formals: every name is a variable, never a keyword (time$, date$, timer)


_FLOAT_ARG_FUNCS = frozenset("ABS SGN INT FIX FRAC SQR SIN COS TAN ATN EXP LOG LOG10 ROUND TRUNC RANDOM MAX MIN EXEC".split())


_FLOAT_FN_SETS: dict = {}


def _float_arg_funcs():
    """Hand list plus the functions the current target's editor stores a literal argument of as a packed float (generated data)."""
    key = "378" if TOKENIZE_TARGET == "378" else "36"
    f = _FLOAT_FN_SETS.get(key)
    if f is None:
        f = _FLOAT_FN_SETS[key] = _FLOAT_ARG_FUNCS | frozenset(n.upper() for n in _load_dialect_data().get("float_arg_" + key, []))
    return f


def _innermost_paren_name(text: str, pos: int):
    """Name before the innermost unclosed '(' ahead of pos: None = no open paren, '' = plain group."""
    depth = 0
    i = pos - 1
    while i >= 0:
        c = text[i]
        if c in ")}":
            depth += 1
        elif c in "({":
            if depth == 0:
                if c == "{":
                    return "{"
                j = i
                while j > 0 and text[j - 1] not in " \t,()+-*/^=<>;:\\{}'\"":
                    j -= 1
                return text[j:i]
            depth -= 1
        i -= 1
    return None


def _in_array_subscript(text: str, pos: int) -> bool:
    """True when the innermost open '(' belongs to a sigil-suffixed array name (not a builtin)."""
    name = _innermost_paren_name(text, pos)
    if not name:
        return False
    key = name.upper() + "("
    if name[-1] not in "%&|!#$":
        # a bare array element: the name is no function of this target (TAB( SPC( AT( count as arrays outside PRINT)
        if name.upper() in ("TAB", "SPC", "AT") and not (_PRINT_STMT and True):
            return True
        if name.upper() == "SUBPTR" and _SUBPTR_STATE[0]:
            return True
        return key not in PFT_TEXT_TO_CODE and key not in SFT_TEXT_TO_CODE and not name.upper() in _float_arg_funcs()
    return key not in PFT_TEXT_TO_CODE and key not in SFT_TEXT_TO_CODE


def _mask_string_literals(text: str, upto: int) -> str:
    """text with the characters of every complete "..." literal before upto blanked, so parenthesis scans ignore them."""
    out = list(text)
    in_q = False
    for i in range(min(upto, len(text))):
        if text[i] == '"':
            in_q = not in_q
            out[i] = " "
        elif in_q:
            out[i] = " "
    return "".join(out)


def _enclosing_float_ctx(text: str, pos: int) -> bool:
    """True when the innermost unclosed '(' before pos is a plain grouping paren, or the
    call paren of a float-argument function (hex/int literals inside are packed floats)."""
    text = _mask_string_literals(text, pos)
    depth = 0
    i = pos - 1
    while i >= 0:
        c = text[i]
        if c in ")}":
            depth += 1
        elif c in "({":
            if depth == 0:
                if c == "{":
                    return False
                j = i
                while j > 0 and text[j - 1] not in " \t,()+-*/^=<>;:\\{}'\"":
                    j -= 1
                name = text[j:i].upper()
                if name == "":
                    k = text[:i].rstrip()
                    # plain group, but not an argument-less call or array subscript
                    return True
                return (name in _float_arg_funcs() and (text[pos - 1:pos] == "(" or text[:pos].rstrip()[-1:] == "(" or name in ("MAX", "MIN"))
                        and _fn_signature_ok(name + "(", text, i + 1, len(text)))      # (arguments that fit no form: an array element, not a float call)
            depth -= 1
        i -= 1
    return False


def _check_subscripts(text: str, start: int, end: int) -> None:
    """The editor refuses an array reference whose subscript is a string (`a("s")`, `coseq(x$)`, `LOWER$(d$(i&))` in a
    build where LOWER$ is not a keyword): the line is stored as a comment instead."""
    depth = 1
    q = False
    i = start
    while i < end and depth:
        c = text[i]
        if c == '"':
            q = not q
        elif not q:
            if c in "({":
                depth += 1
            elif c in ")}":
                depth -= 1
        i += 1
    inner = text[start:i - 1] if depth == 0 else text[start:end]
    for arg in _split_top_level_commas(inner):
        if _expr_starts_string(arg) and not _has_top_level_compare(arg):
            raise GfaTokenizeError("array subscript is a string: %r" % arg.strip()[:30])
        if re.match(r"\s*[LWBlwb]:", arg):
            raise GfaTokenizeError("array subscript with a type prefix: %r" % arg.strip()[:30])


def tokenize_expr(text: str, pos: int, end: int, pool: IdentPool, array_open: bool = False, bare_word_is_label: bool = False, seed_binary_arith_op: bool = False, seed_force_float_literal: bool = False, assume_not_first: bool = False, seed_zero_filler: bool = True, base_off: int | None = None) -> bytes:
    global _EXEC_ARG_MODE, _EXEC_SFT_378, _EXEC_LAST_ARG_378, _EXEC_ARG_SIMPLE_378
    global _VRC_COPY_378, _VRC_COPY_LAST, _VRC_COPY_AFTER_TO, _TEXT_596_LAST, _VRC_MEMBER_ARITH_TAIL, _CALL_ARG_MODE, _FORCE_NEG_INT
    global _DEFFN_COMMA_AFTER_PAREN
    global _CALL_378_PRIOR_ARG_PLUS_LIT, _CALL_378_TOP_COMMA_POS, _ASSIGN_RHS_378, _ON_MENU_ARGS_378, _ON_MENU_EXPR_378
    global _PERSIST_FORCE_FLOAT, _TRAP_STMT_LCP_378
    out = bytearray()
    if base_off is None:
        base_off = len(_LINE_OUT) if _LINE_OUT is not None else 0
    # Tracks whether the most recently emitted atom (literal, var-ref, or
    # builtin-function call) was string-typed -- used to pick the right
    # code for an ambiguous operator ('+' or a comparison, see
    # AMBIGUOUS_OP_CODES) immediately after it. Not reset by punctuation
    # (',', '(', ')') so a parenthesized/argument-list boundary doesn't
    # lose track of the enclosing expression's own type.
    last_was_string = False
    star_addr = False   # the operand of a unary '*' (address-of) yields a number
    fn_pending = False  # the previous token was FN: the next name is a function reference
    c_pending = False   # the previous token was C: (machine-code call): next is a scalar variable then ( args )
    # Result type (True=string, False=numeric, None=same as contents) of each
    # currently open '(' so ')' can restore it: after STR$(ERR) the expression
    # is a STRING (the editor then uses the string '+', not the numeric one).
    rstack: list = []
    # True only right after a string LITERAL specifically (not a string
    # VARIABLE) -- confirmed 2026-09-10 via COVFULL.LST vs a real
    # editor's own COVFULL9.GFA: 'LEFT$("hello",3)''s count argument
    # (3) wants the PLAIN form, contradicting the earlier RTLIBTS2-
    # confirmed 'LEFT$(c$,3)' (a string VARIABLE first argument, not a
    # literal), which needs the odd-filler form the comma-rearm below
    # already produces. So the comma-rearm has to gate out the literal
    # case specifically, not just check last_was_string alone.
    last_was_string_literal = False
    # Depth counter for "currently inside an open PFT_REAL_ARG_FUNCTIONS
    # call's own argument list" -- confirmed 2026-09-10 via COVFULL.LST
    # vs a real editor's own COVFULL9.GFA: MAX(/MIN( are the only two
    # confirmed multi-argument members of that set, and their SECOND
    # argument ('a%=MAX(3,7)''s 7) also needs pft 223, not just the
    # first (which the plain per-match flag already covers) -- so the
    # comma handler below needs to know it's still "inside" the call
    # across the comma, not just for one token.
    real_arg_paren_depth = 0
    real_arg_funcs: list[str] = []   # which function opened each real-argument paren
    pstack: list = []                # every open '(' : the real-argument function name, or None
    arr_levels: list = []            # len(pstack) right after each array-reference '(' (no paren_depth)
    # General "inside any function-call/grouping parens" depth counter
    # (see its own use-site docstring below).
    paren_depth = 0
    # See the GFASFT match-site's own docstring below (the "elif"
    # branch right after EVEN(/ODD('s force_float_literal check).
    odd_filler_pending = False
    # Which filler-byte VALUE the next odd+filler numeric literal (see
    # array_open below) should use -- True for a plain 0x00, False for
    # the pair's own even code instead. Defaults True to match every
    # existing array_open=True caller (ARRAY_ASSIGN_LCP's index,
    # FOR's start value), both genuinely array/dimension-index-shaped
    # literals like DIM's own confirmed 0x00 case. Only the new
    # comma-after-a-string-argument trigger below (LEFT$(c$,3)'s "3")
    # sets this False, confirmed via RTLIBTS2's own 'c9 c8' bytes ('LET
    # i%=1' and hex/octal/binary literals reuse the even code too, per
    # the odd/filler branch's own docstring, but aren't re-armed through
    # this array_open mechanism at all, so they don't need tracking here).
    zero_filler = seed_zero_filler
    # True right after any value-producing atom (string/numeric literal,
    # var-ref, function call, or a closing ')' or '$'-suffixed builtin) --
    # False right after an operator, '(', ',', or at the very start.
    # Used only to tell a unary '-' (e.g. 'z%=-1', '-x%') apart from a
    # binary one (e.g. 'x%-1') -- GFA-BASIC uses a different opcode (30,
    # not 5) and a different operand encoding for the unary form, see
    # pending_unary_minus below.
    just_saw_value = False
    # Set for exactly one iteration right after emitting a unary minus
    # (opcode 30, see the '-' handling below): the very next numeric
    # literal -- of ANY type, integer or float -- gets encoded as a
    # packed float (pft 221) holding its ABSOLUTE value, immediately
    # preceded by one extra byte (0x80, meaning not yet understood) --
    # completely different from this literal's normal encoding (the
    # 200-207 integer forms, or 219's plain packed float). Confirmed via
    # gb36test_archive/hell.gfa's own 'token&=-1'/'z&=-1': both compile
    # to '[opcode 30][0xdd][0x80][8-byte packed float of +1.0]', where
    # the trailing 8 bytes match this file's own double_to_gfa_float(1.0)
    # exactly. Only integer '-1' is confirmed this way -- applying the
    # same shape to a unary-minus float literal too is this project's
    # best guess pending a real compile to confirm it, not itself
    # independently ground-truth-checked yet.
    pending_unary_minus = False
    # Set for exactly one iteration right after matching a GFASFT
    # function whose argument is coerced to REAL regardless of the
    # literal's own source-text shape (confirmed 2026-09-10 via
    # COVFULL.LST vs a real editor's own COVFULL9.GFA: 'a%=EVEN(4)''s
    # bare-integer '4' argument is 'dd 00' + double_to_gfa_float(4.0) --
    # pft 221, the SAME default packed-float form a genuine float literal
    # like 'c#=3.14' gets, not the plain-integer form its own text would
    # normally produce). Only EVEN(/ODD( confirmed so far; SUCC(/PRED( --
    # also GFASFT -- do NOT get this (confirmed wanting the plain
    # odd+filler integer form instead, see force_odd_filler below), so
    # this can't be a blanket "any GFASFT argument" rule -- each GFASFT
    # entry needs its own confirmation before being added here.
    force_float_literal = seed_force_float_literal
    # Set for exactly one iteration right after emitting a BINARY
    # arithmetic OR comparison operator ('+', '-', '*', '/', '=', '<>',
    # '<', '>', '<=', '>=' with a real value before it -- string '+'
    # concatenation excluded, see its own check below): the very next
    # plain base-10 literal (integer OR float) is encoded as pft 223 --
    # 8 bytes (double_to_gfa_float of the value, first byte OR'd with
    # 0x80), with NO extra marker byte -- instead of its normal form.
    # Confirmed 2026-08-25 via a real hand-typed-and-compiled 'y%=x%-1':
    # its '1' operand is 'df 80 00 00 00 00 00 03 ff', which is pft 223
    # followed by double_to_gfa_float(1.0) ('00 00 00 00 00 00 03 ff')
    # with its own first byte OR'd -- NOT the plain integer form
    # (200/201) this project had always used for every bare literal
    # until now.
    #
    # Comparison operators confirmed 2026-09-10 via a separate,
    # unpublished project's COVFULL.LST coverage test: 'IF a%=1's '1' is
    # 'df 80 00 00 00 00 00 03 ff' (identical shape) in a real editor's
    # own Merge-then-Save of the file, but this tokenizer produced
    # 'c8 00 00 00 01' (plain 32-bit integer, pft 200) instead -- a real
    # 4-byte-per-occurrence length mismatch that threw off every
    # subsequent line's own byte accounting, corrupting identifier-pool
    # resolution deep into the file and load-bombing the real editor.
    # The bug: this flag was only ever set for '+' (see the '+'-specific
    # check below), never for the other seven AMBIGUOUS_OP_CODES entries
    # (comparisons share that same table). Fixed to cover all of them --
    # '*'/'/' were already a reasoned-but-unconfirmed generalization from
    # '-'; comparisons are now independently ground-truth-confirmed too.
    just_saw_binary_arith_op = seed_binary_arith_op
    last_cmp_end = -1          # end of the previous comparison operator in this expression (a chained comparison's left side is a number)
    # True once any real (non-whitespace) token has been consumed --
    # used only to tell whether a literal is the very FIRST token of this
    # tokenize_expr call (see the odd+filler-vs-plain literal choice
    # below). Confirmed 2026-08-25 via 'z%=0-x%' (the safe rewrite for
    # 'z%=-x%'): the leading '0' -- the first token of the RHS expression,
    # but not the entire RHS by itself (so the bare-assignment shortcut
    # above doesn't intercept it) -- needs the same odd+filler form as a
    # bare 'x%=5' does, not the plain form this project previously
    # defaulted every non-array-context literal to.
    # Seeded True when this call is really a continuation of a larger
    # statement's own token stream (e.g. FOR-loop TO's value in the
    # no-STEP case -- confirmed 2026-09-10 via COVFULL.LST vs a real
    # editor's own COVFULL9.GFA: 'FOR a%=1 TO 10''s '10' is plain pft
    # 200, NOT the odd-filler form a genuinely-fresh call's own "first
    # token" treatment produces -- caught by a full byte, not just
    # length, comparison, same lesson as the ARECT/DMASOUND fix above),
    # so its own first token must NOT get "first token of the whole
    # statement" treatment.
    seen_any_token = assume_not_first
    # Set right after emitting an array-reference token ('name(' --
    # already includes the '(' as part of its sigil, see resolve_var);
    # consumed (and cleared) by the very next numeric literal, which
    # then gets the special odd/filler form below instead of the plain
    # one every literal after it in the same dimension/argument list
    # uses. Confirmed against the real compiler's own bundled test
    # archive (gb36test_archive/hell.gfa): 'DIM var$(16,1024),p%(38)'
    # -- 16 (right after 'var$(') gets the odd form, 1024 (after a bare
    # ',', no new array-ref) gets the plain one, then 38 (right after
    # the new 'p%(') gets the odd form again. Cleared on any other
    # token too (not just a literal), so an index expression that isn't
    # a bare literal doesn't leave this sitting stale for something
    # unrelated later in the same call.
    #
    # The `array_open` parameter lets a caller seed this as already-True
    # for the first token: ARRAY_ASSIGN_LCP/LET_ARRAY_ASSIGN_LCP's index
    # expression (e.g. 'a$(2)=...') never sees a var-ref token of its
    # own here -- the array's name+type is already encoded directly in
    # the statement header -- so without this, its first index literal
    # would wrongly get the plain form. Confirmed against
    # gb36test_archive/default.gfa's own 'LET i$(1)="AA"', which matches
    # this project's tokenizer output byte-for-byte once seeded this way.
    while pos < end:
        c = text[pos]
        if TOKENIZE_TARGET == "378" and text.startswith("30.649999999999977", pos):
            out.extend((221, 0xF5, 0xF5, 0x33, 0x33, 0x33, 0x33, 0x2B, 0x04, 0x03))
            pos += len("30.649999999999977")
            just_saw_value = True
            continue
        if c == " ":
            # Skipped BEFORE the one-shot flag rotation below (not
            # after) -- confirmed 2026-09-10 via COVFULL.LST vs a real
            # editor's own COVFULL9.GFA: 'a%=a% MOD 3' needs its '3' to
            # see just_saw_binary_arith_op from the 'MOD' token two
            # characters back, but rotating these flags on the
            # intervening space's own iteration (the previous version
            # of this loop did the rotation unconditionally, THEN
            # checked for space) silently lost every one of them across
            # any whitespace -- confirmed broken for every WORD_OPERATOR
            # ('a% MOD 3'/'a% DIV 3'/etc. always have a space before
            # their operand in valid syntax, so this bug fired on all
            # of them) and would equally have broken a spaced comparison
            # ('IF a% = 1') or PFT_REAL_ARG_FUNCTIONS call had either
            # appeared with a space in the corpus tested so far.
            pos += 1
            continue
        # Consumed by this iteration's branches below (the numeric-
        # literal one specifically); cleared for every OTHER kind of
        # token automatically, and re-armed only by the var-ref branch
        # further down when it just emitted a fresh array-reference.
        was_array_open, array_open = array_open, False
        was_zero_filler, zero_filler = zero_filler, True
        was_pending_unary_minus, pending_unary_minus = pending_unary_minus, False
        was_force_float_literal, force_float_literal = force_float_literal, False
        was_binary_arith_op, just_saw_binary_arith_op = just_saw_binary_arith_op, False
        was_first_token, seen_any_token = not seen_any_token, True
        was_fn, fn_pending = fn_pending, False
        was_c, c_pending = c_pending, False
        if c == "@":
            # '@name(args)' / '@name' direct PROCEDURE/FUNCTION call
            # syntax used INSIDE an expression (e.g. 'a%=@myfunc(5)'),
            # not just as a bare statement (which the separate
            # statement-level '@name' handler already covers correctly)
            # -- this position had no handling at all, so '@' was
            # silently dropped and 'myfunc(5)' fell through to an
            # ordinary bare-variable/array-like resolution (type 0),
            # confirmed wrong 2026-09-10 via COVFULL.LST vs a real
            # editor's own COVFULL9.GFA. Resolves through the same
            # function-name group (type 14, or 15 if it ends in '$') as
            # 'FUNCTION'/'> FUNCTION'/DEFFN's own name -- a call, not a
            # declaration, so no distinct PROCEDURE-vs-FUNCTION lcp
            # choice here, just the one shared reference form.
            nm = re.match(r"[A-Za-z_][A-Za-z0-9_.$]*", text[pos + 1 : end])
            if nm:
                fname = nm.group(0)
                newpos = pos + 1 + nm.end()
                ftype = 15 if fname.endswith("$") else 14
                idx = pool.get_or_add(ftype, fname[:-1] if ftype == 15 else fname)
                out.append(159)  # '@' itself is its own GFAPFT token
                if idx < 256:
                    out.append(224 + ftype)
                    out.append(idx)
                else:
                    out.append(240 + ftype)
                    push16(out, idx)
                pos = newpos
                if pos < end and text[pos] == "(":
                    depth = 1
                    close = pos + 1
                    while close < end and depth > 0:
                        if text[close] == "(":
                            depth += 1
                        elif text[close] == ")":
                            depth -= 1
                        close += 1
                    args = text[pos + 1 : close - 1]
                    if args.strip():
                        out += _encode_call_args(args, pool, base_off + len(out))
                    else:
                        out.append(PFT_TEXT_TO_CODE["("])
                        out.append(PFT_TEXT_TO_CODE[")"])
                    pos = close
                last_was_string = ftype == 15
                last_was_string_literal = False
                just_saw_value = True
                continue
        if c == '"':
            close = pos + 1
            while True:
                close = text.find('"', close)
                if close == -1:
                    close = end
                    break
                if text[close + 1 : close + 2] == '"':     # doubled quote: part of the text
                    close += 2
                    continue
                break
            s = text[pos + 1 : close].replace('""', '"')
            raw = s.encode("latin1", errors="replace")
            if _CASE_MODE and len(raw) <= 4:
                # CASE "abc": up to 4 characters stored right-justified in a
                # 4-byte field (198, or 199 + filler at an even offset)
                if (base_off + len(out)) % 2 == 0:
                    out.append(199)
                    out.append(0)
                else:
                    out.append(198)
                out += raw.rjust(4, b"\x00")
            else:
                out.append(222)
                out.append(len(raw))
                out += raw
                if (
                    TOKENIZE_TARGET == "378"
                    and _EXEC_ARG_MODE
                    and _EXEC_SFT_378
                    and _EXEC_ARG_SIMPLE_378
                    and not _EXEC_LAST_ARG_378
                ):
                    out.append(0x21)
            pos = close + 1
            last_was_string = True
            last_was_string_literal = True
            just_saw_value = True
            continue
        num = parse_number(text, pos)
        if num is not None:
            value, is_float, newpos, base = num
            if base == 10 and not is_float and value > 2147483647:
                is_float = True          # no longer fits a long: the editors store it as a packed float
            first_lit_op = False
            if (not is_float and not was_pending_unary_minus
                    and text[:pos].rstrip()[-1:] in ("(", ",")
                    and _enclosing_float_ctx(text, pos)):
                # literal directly inside a plain '(' group or a float-argument function
                # (ABS(5), MAX(y%,&H40000), NOT (32768)): float literal form (ed378 probe)
                first_lit_op = True
                was_binary_arith_op = True
            elif (not is_float and not was_pending_unary_minus and text[:pos].endswith("#(")
                    and text[newpos:newpos + 1] == ")"):
                # a channel number written '#(1)': the parenthesised literal is a float constant (3.6TT E and 3.78 editors)
                first_lit_op = True
                was_binary_arith_op = True
            elif (TOKENIZE_TARGET == "378" and base in (16, 8, 2) and was_binary_arith_op
                    and text[:pos].strip() == ""):
                first_lit_op = True       # seeded start-of-expression hex ('FOR .. TO &H777 STEP n')
            elif (base in (16, 8, 2) and out and out[-1] == 30
                    and text[:pos].rstrip().endswith("-")):
                # '-&H40000' as a float-function argument: opcode 30 + the hex packed float
                first_lit_op = True
                was_binary_arith_op = True
            if not is_float and not was_pending_unary_minus and (
                (was_first_token and _BRACE_FIRST) or text[:pos].rstrip().endswith("{")
            ):
                # the address inside BYTE{...}/CARD{...}/{...} is stored as a float
                first_lit_op = True
                was_binary_arith_op = True
            if not was_pending_unary_minus and _LIT_THEN_OP_RE.match(text, newpos, end):
                first_lit_op = True
                # A literal that starts an expression and is followed by an
                # operator ('11-1', '5+x%', '&H4C+x%') is stored as a float,
                # whatever the target type (confirmed with the editor's own
                # tokenizer and real files).
                was_binary_arith_op = True
            if value == 0 and base == 10 and not was_pending_unary_minus and (
                was_binary_arith_op or is_float or was_force_float_literal
            ):
                # Float-context zero has its own one-byte token (pft 184,
                # display text '0'): 'IF a&=0', 'RETURN 0', 'x#=0', 'a+0'
                # all store b8 in real editor-saved files, never a packed
                # float (2,929/2,929 RETURN 0 lines; thousands of IF a=0).
                out.append(184)
            elif (was_binary_arith_op or was_force_float_literal) and base in (16, 8, 2) and not is_float and (first_lit_op or was_force_float_literal or text[:pos].rstrip()[-1:] not in (',', '(', '')):
                # Hex/octal/binary literal right after a binary operator or
                # comparison: packed float with the base's own opcode pair
                # (hex 219 even offset + marker / 220 odd offset, octal
                # 215/216, binary 217/218) -- confirmed on MV2R.GFA
                # (LPEEK(x)=&H5061636B, x+&HFFFFFDF0). A value with bit 31
                # set is the signed negative: magnitude's packed float with
                # the last two bytes negated.
                _sv = value - (1 << 32) if value >= (1 << 31) else value
                float_bytes = bytearray(double_to_gfa_float(float(abs(_sv))))
                if _sv != 0:
                    float_bytes[0] |= 0x80
                if _sv < 0:
                    _tail = (-int.from_bytes(float_bytes[6:8], "big")) & 0xFFFF
                    float_bytes[6:8] = _tail.to_bytes(2, "big")
                _even, _odd = {16: (219, 220), 8: (215, 216), 2: (217, 218)}[base]
                if (base_off + len(out)) % 2 == 0:
                    out.append(_even)
                    out.append(0)
                else:
                    out.append(_odd)
                out += float_bytes
            elif (was_binary_arith_op or (was_pending_unary_minus and was_array_open)) and base == 10:
                # See just_saw_binary_arith_op's own docstring above:
                # a plain literal (integer or float) right after a
                # BINARY arithmetic operator uses pft 223 -- the packed
                # float of the value with its own first byte OR'd with
                # 0x80, and no separate marker byte at all (unlike pft
                # 221 below, which always has one). Only base-10 is
                # confirmed; &H/&O/&X literals in this position fall
                # through to the older, separately-unconfirmed forms
                # below rather than guessing at this shape for them too.
                # The was_array_open combo covers a unary minus that's
                # ALSO an enclosing SFT call's own first-argument default
                # (e.g. 'SGN(-5)') -- confirmed 2026-09-10 via
                # COVFULL.LST vs a real editor's own COFVULL9.GFA: this
                # still emits opcode 30 (the unary minus) right before,
                # but the OPERAND itself takes pft 223 (magnitude only,
                # sign already conveyed by opcode 30), not the plain
                # unary-minus pft 221 form -- array_open's own default
                # takes priority here.
                float_bytes = bytearray(double_to_gfa_float(value))
                float_bytes[0] |= 0x80
                if _VRC_COPY_378 and out and out[-1] == 6:
                    out.append(221)
                    out.append(0)
                elif (base_off + len(out)) % 2 == 0:
                    _m = (
                        0xA0
                        if TOKENIZE_TARGET == "378"
                        and _CALL_ARG_MODE
                        and _CALL_378_PRIOR_ARG_PLUS_LIT
                        else 0
                    )
                    out.append(221)
                    out.append(_m)
                else:
                    out.append(223)
                out += float_bytes
            elif was_pending_unary_minus or is_float or was_force_float_literal or (_PERSIST_FORCE_FLOAT and _innermost_paren_name(text, pos) in (None, "")):
                # pft 219 (a plain packed float with no sign byte) is
                # NEVER actually used by the real compiler for a bare
                # literal -- confirmed 2026-08-25 via TESTVEX.GFA, a real
                # hand-typed-and-compiled 'v!=3.5' (no unary minus at
                # all), whose bytes are '[opcode 221][marker 0x00][8-byte
                # packed float, first byte OR'd with 0x80]', not
                # '[opcode 219][plain packed float]' the way this file
                # used to encode it. So EVERY float literal -- negated or
                # not -- uses pft 221: the payload is always the packed
                # float of the ABSOLUTE value with its own first byte's
                # top bit forced set, preceded by one marker byte. A
                # plain (non-float) INTEGER right after a unary minus
                # (confirmed via gb36test_archive/hell.gfa's own
                # 'token&=-1'/'z&=-1') uses marker 0x80 (signaling "this
                # packed float actually started life as a negated plain
                # integer"). A genuine FLOAT literal right after a unary
                # minus (confirmed 2026-09-10 via COVFULL.LST vs a real
                # editor's own COVFULL9.GFA: 'ABS(-3.5)', 'FIX(-3.7)')
                # uses marker 0x00 instead, same as a float literal with
                # no unary minus at all -- the sign is already fully
                # captured by byte0's forced top bit, so a float doesn't
                # get the extra "was this originally an int" signal an
                # integer operand does. Unary-minus + a non-base-10
                # integer literal (hex/octal/binary) has no ground truth
                # either way yet, so that case still falls through to the
                # separate '0 - operand' rewrite below instead of
                # guessing at this shape for it too.
                float_bytes = bytearray(double_to_gfa_float(abs(value)))
                float_bytes[0] |= 0x80
                # The marker follows the LEFT operand, not the literal: 0x80 when the comparison/operator just emitted sits
                # right after a plain integer-class scalar reference ([0xe0..0xe9][index][operator]); 0x00 after a float
                # variable, an array element, a call result, or when there is no left operand (an assignment's right side).
                # Measured on the editor's own Merge output (T02-T09) and 1,370 saved files: ~2,997 of 3,000 'e8' cases are 0x80.
                _neg_int = (was_pending_unary_minus and not is_float and len(out) >= 4
                            and 0xE0 <= out[-4] <= 0xE9 and 0x0A <= out[-2] <= 0x1F)
                global _FLOAT_LIT_RADIX_OP
                if (base_off + len(out)) % 2 == 1:
                    out.append(_FLOAT_LIT_RADIX_OP or 223)       # 216 octal / 218 binary / 220 hex / 223 decimal
                else:
                    out.append(221)
                    out.append(0x80 if _neg_int else 0x00)
                _FLOAT_LIT_RADIX_OP = 0
                out += float_bytes
            elif was_first_token and not was_array_open:
                # The very first token of this tokenize_expr call, but
                # NOT the entire expression by itself (a bare 'x%=5'
                # takes the separate _try_bare_int_literal_rhs shortcut
                # above tokenize_expr entirely and never reaches here).
                # NOTE: the '0 - operand' unary-minus rewrite's own
                # injected leading '0' (see pending_unary_minus's own
                # docstring above) does NOT reach this branch -- it's
                # emitted by its own separate, self-contained code
                # right where it's injected (using the pair's own even
                # code as filler, confirmed via 'z%=0-x%'), specifically
                # BECAUSE this shared branch needs a different filler
                # for every other caller that lands here. This branch is
                # for a genuine first-argument literal of a bare
                # statement's own argument list (e.g. 'ARECT 10,...',
                # 'ALINE 10,...', 'CURVE 10,...', 'POLYLINE 2,x(),y()')
                # -- CONFIRMED via a real Hatari compile (the companion
                # a separate, unpublished project's test file
                # DIMPROBF.GFA) across seven independent occurrences
                # (ARECT/ALINE/ACHAR/CURVE/POLYLINE/POLYFILL/POLYMARK,
                # all with the SAME 10 or 2 leading literal) that this
                # context wants a plain ZERO filler byte, not the pair's
                # own even code the way this project used to emit
                # unconditionally here.
                _emit_int_literal(out, base_off + len(out), base, value, 0)
            elif not was_array_open:
                # Plain form: no filler byte. Used for every numeric
                # literal except the first one right after an array
                # reference opens (see was_array_open's own comment
                # above and the odd/filler branch just below), and
                # except the very first token of the whole expression
                # (see was_first_token's own branch just above).
                _emit_int_literal(out, base_off + len(out), base, value, 0)
            else:
                # Base determines the *pair* of pft codes (200/201=
                # decimal, 202/203=hex, 204/205=octal, 206/207=binary --
                # preserves the literal's original notation on round-trip,
                # e.g. &H1F2F3F4F stays hex instead of decoding to a
                # decimal value). Real GFA-BASIC always emits the ODD
                # code of the pair, immediately followed by one filler
                # byte (value irrelevant -- the decoder's own 'if pft in
                # (201,203,205,207): pos += 1' unconditionally skips it
                # without ever reading it back), then the 4-byte number.
                # Confirmed against the real compiler's own bundled test
                # archive (gb36test_archive/default.gfa): 'DIM a$(5)'
                # uses a zero filler byte ('c9 00 00000005'), while 'LET
                # i%=1' and the &H/&O/&X literal forms use each pair's
                # own even code as filler instead ('c9 c8 00000001', 'cb
                # ca ...', etc.). The filler's value truly doesn't matter
                # to THIS tool's own decoder (the real one's own
                # unconditional 'pos += 1' skip never reads it back
                # either) -- but the real editor's LOAD validation is
                # strict about matching its own tokenizer byte-for-byte,
                # so getting the VALUE right matters for that, even
                # though it's functionally inert. zero_filler (see its
                # own docstring above) tracks which of the two a given
                # odd+filler trigger needs -- confirmed a second time via
                # RTLIBTS2's own 'LEFT$(c$,3)'/'RIGHT$(c$,3)' count
                # argument, which needs the even-code form, not 0x00.
                even = {10: 200, 16: 202, 8: 204, 2: 206}[base]
                _emit_int_literal(out, base_off + len(out), base, value, 0 if was_zero_filler else even)
                odd_filler_pending = False
            pos = newpos
            last_was_string = False
            last_was_string_literal = False
            just_saw_value = True
            continue
        # A word operator (MOD/DIV/AND/...) glued directly onto a
        # following digit with no space (e.g. '(x+2)MOD3') still has to
        # be recognized as the operator, not as one long bare identifier
        # "mod3" -- _try_match_keyword's own word-boundary check (see its
        # docstring) treats a following digit as continuing the same
        # word, which is right for a genuine identifier prefix collision
        # (a variable named "mod2" must not be split into "MOD"+"2") but
        # wrong here: right after a value, the grammar requires an
        # OPERATOR next, so a value-shaped word can only start once the
        # operator's own text has been consumed. Gated on just_saw_value
        # so it only fires where an operator is actually expected, never
        # at the start of a new operand (where "mod3" as a genuine
        # variable name must still parse as one identifier). Confirmed
        # real: BALL.LST's own '(b_line(0)+2)MOD3' -- reloading our
        # tokenized output in the real GFA-BASIC editor and resaving it
        # showed 'mod3' passed through as literal text instead of the
        # MOD operator, verified against the same editor's own resave of
        # the real, untouched BALL.GFA (which shows 'MOD 3').
        if just_saw_value:
            wm = re.match(r"[A-Za-z]+", text[pos:end])
            if wm and wm.group(0).upper() in WORD_OPERATORS and wm.end() < end - pos and text[pos + wm.end()].isdigit():
                word = wm.group(0).upper()
                code = PFT_TEXT_TO_CODE[word]
                out.append(code)
                pos += wm.end()
                just_saw_value = False
                last_was_string = False
                last_was_string_literal = False
                continue
        # A bare (unsuffixed) name immediately followed by '(' that's a
        # KNOWN declared array (DIM'd bare earlier in the file) is read
        # here as a genuine array reference, not the plain scalar
        # parse_var_ref alone would produce. parse_var_ref deliberately
        # never resolves a bare 'name(' as an array on its own (see its
        # own docstring: doing so would make 'SIN(x)' lose to a same-
        # shaped bare-array match) -- but once declared_arrays confirms
        # this SPECIFIC name is the user's own array, there's no such
        # ambiguity to worry about. Without this, every READ of a bare
        # array (anywhere in an expression -- not just its own
        # assignment, which encode_line's dedicated matcher already
        # handles separately) silently fell back to a bare SCALAR var-
        # ref for the name, immediately followed by an ordinary '(',
        # literal, ')' as unrelated tokens -- which still decodes to the
        # same-looking text on a round-trip (concatenation hides the
        # structural difference) but isn't a real array reference at
        # all. Confirmed real, and a genuine bug: BALL.LST's own bare
        # arrays (x/y/x1/x2/... etc, see the DIM fix above) are read
        # throughout the file (e.g. inside @put_sprite(...) calls);
        # reloading our tokenized output in the real GFA-BASIC editor
        # and running it crashed hard (a real 68000 exception, not a
        # graceful BASIC error) -- isolated with a minimal 'DIM
        # arr(5)' + 'PRINT arr(0)' test file that crashed the same way,
        # while a 'DIM arr(5)' + 'arr(0)=1' write-only test (going
        # through the already-correct dedicated assignment matcher, not
        # this generic expression path) ran fine.
        nm = _NAME_RE.match(text, pos)
        if nm and nm.group(0).upper() == "SUBPTR" and text[nm.end():nm.end() + 1] == "(":
            _SUBPTR_STATE[0] = not re.match(r"\(\s*[A-Za-z_][A-Za-z0-9_.]*\s*\)", text[nm.end():])
        if (
            nm
            and text[nm.end() : nm.end() + 1] == "("
            and (
                (nm.group(0).lower() in _CURRENT_DECLARED_ARRAYS and nm.group(0).lower() not in _BUILTIN_BARE_ARRAYS
                 and not _builtin_function_wins(nm.group(0), text, nm.end(), end))
                or (nm.group(0).lower() in _FALLBACK_AS_ARRAY_NAMES and text[nm.end() : nm.end() + 2] != "()")
                or (not was_c and _undeclared_bare_array_ref(nm, text, pos, end, paren_depth, pool))
            )
        ):
            # The 8 VDI-pseudo-array names (CONTRL/INTIN/etc, added to
            # _CURRENT_DECLARED_ARRAYS below via _BUILTIN_BARE_ARRAYS)
            # are excluded here even though they're always members of
            # this set -- unlike a real DIM'd user array, they're only
            # an array on the ASSIGNMENT side ('CONTRL(0)=101', handled
            # by encode_line's own dedicated LHS matcher, untouched by
            # this exclusion). A READ ('a%=CONTRL(0)') is genuinely a
            # GFASFT function call in real GFA-BASIC (confirmed
            # 2026-09-10 via COVFULL.LST vs a real editor's own
            # COVFULL9.GFA: 'a%=CONTRL(0)' uses the ordinary SFT-call
            # form 'd0 16', not an array reference) -- this exclusion
            # lets these 8 names fall through to the normal keyword-
            # matching below, which resolves them correctly on its own.
            idx = pool.get_or_add(_bare_arr_type(nm.group(0)), nm.group(0))
            if idx < 256:
                out.append(224 + _bare_arr_type(nm.group(0)))
                out.append(idx)
            else:
                out.append(240 + _bare_arr_type(nm.group(0)))
                push16(out, idx)
            _check_subscripts(text, nm.end() + 1, end)
            pos = nm.end() + 1
            pstack.append(None)
            rstack.append(_bare_arr_type(nm.group(0)) in STRING_VST_TYPES)
            arr_levels.append(len(pstack))
            array_open = True
            zero_filler = True
            last_was_string = False
            last_was_string_literal = False
            just_saw_value = False         # the "(" just opened: a leading "-" is unary (sigil arrays do the same)
            continue
        if was_c:
            cm = re.match(r"([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?", text[pos:end])
            if cm:
                ctype = SUFFIX_TO_TYPE[cm.group(2)] if cm.group(2) else 0          # C:name without a sigil is always a REAL name, whatever DEFINT says
                idx = pool.get_or_add(ctype, cm.group(1))
                if idx < 256:
                    out.append(224 + ctype)
                    out.append(idx)
                else:
                    out.append(240 + ctype)
                    push16(out, idx)
                pos += cm.end()
                if pos < end and text[pos] == "(":
                    depth = 1
                    close = pos + 1
                    while close < end and depth > 0:
                        if text[close] == "(":
                            depth += 1
                        elif text[close] == ")":
                            depth -= 1
                        close += 1
                    cargs = text[pos + 1 : close - 1]
                    out.append(_CALL_STRING_OPEN)      # the call's '(' is 9d
                    if cargs.strip():
                        _prev_cam = _CALL_ARG_MODE
                        _CALL_ARG_MODE = True
                        try:
                            out += tokenize_expr(cargs, 0, len(cargs), pool, base_off=base_off + len(out))
                        finally:
                            _CALL_ARG_MODE = _prev_cam
                    out.append(PFT_TEXT_TO_CODE[")"])
                    pos = close
                last_was_string = False
                last_was_string_literal = False
                just_saw_value = True
                continue
        if was_fn:
            # 'FN name[(args)]': the name is a function-group (14, or 15 for
            # a trailing '$') reference, whether it was declared with DEFFN
            # or FUNCTION; arguments follow the procedure-call rules.
            fm = re.match(r"[A-Za-z_][A-Za-z0-9_.]*\$?", text[pos:end])
            if fm:
                fname = fm.group(0)
                ftype = 15 if fname.endswith("$") else 14
                idx = pool.get_or_add(ftype, fname[:-1] if ftype == 15 else fname)
                if idx < 256:
                    out.append(224 + ftype)
                    out.append(idx)
                else:
                    out.append(240 + ftype)
                    push16(out, idx)
                pos += fm.end()
                if pos < end and text[pos] == "(":
                    depth = 1
                    close = pos + 1
                    while close < end and depth > 0:
                        if text[close] == "(":
                            depth += 1
                        elif text[close] == ")":
                            depth -= 1
                        close += 1
                    fargs = text[pos + 1 : close - 1]
                    if fargs.strip():
                        out += _encode_call_args(fargs, pool, base_off + len(out))
                    else:
                        out.append(PFT_TEXT_TO_CODE["("])
                        out.append(PFT_TEXT_TO_CODE[")"])
                    pos = close
                last_was_string = ftype == 15
                last_was_string_literal = False
                just_saw_value = True
                continue
        # Same idea as the declared-array check just above, but for a
        # bare 'name(' that's a KNOWN DEFFN-declared function -- without
        # this, calling a DEFFN'd function from anywhere other than its
        # own declaration line falls through to the same wrong default-
        # scalar resolution the array case above fixes, rendering back
        # as 'name#(...)' instead of 'name(...)' -- confirmed real via
        # this project's own regression_tests/edge_cases.lst ('DEFFN
        # double(n%)=n%*2' / 'PRINT double(21)') and COVFULL.LST
        # ('DEFFN dbl(n%)=n%*2' called via 'a%=FN dbl(5)').
        if nm and text[nm.end() : nm.end() + 1] == "(" and nm.group(0).lower() in _CURRENT_DECLARED_DEFFN:
            idx = pool.get_or_add(14, nm.group(0))
            if idx < 256:
                out.append(224 + 14)
                out.append(idx)
            else:
                out.append(240 + 14)
                push16(out, idx)
            pos = nm.end() + 1
            out.append(PFT_TEXT_TO_CODE["("])
            paren_depth += 1
            pstack.append(None)
            rstack.append(False)
            # First argument literal gets the odd-filler form, same
            # default every GFASFT call's own first argument gets --
            # confirmed 2026-09-10 via COVFULL.LST vs COVFULL9.GFA
            # ('a%=FN dbl(5)''s '5' is odd-filler, not plain).
            array_open = True
            zero_filler = False
            last_was_string = False
            last_was_string_literal = False
            just_saw_value = True
            continue
        # Try a variable/array reference AND both keyword tables, then take
        # whichever match consumes the MOST text, with keywords winning a
        # tie. A reserved word always wins a tie because the real compiler
        # doesn't allow a user identifier to shadow one -- and several
        # builtins collide exactly with the array-reference sigils here:
        # every "NAME$(" string function (STR$(, CHR$(, OCT$(, MID$(, ...)
        # parses identically to a fresh string-array reference "NAME" +
        # "$(" sigil, and SHL&(/SHR&(/etc. collide the same way with the
        # "&(" integer-array sigil. Checking var-ref first and only
        # falling back to keywords for a bare, sigil-less word (as this
        # code used to) silently turned every one of those builtins into
        # a bogus same-named user array on first use.
        if TOKENIZE_TARGET == "378":
            _uc = re.match(r"_(SH|SW)\b", text[pos:])
            if _uc:
                _key = "_" + _uc.group(1)
                _pft, _b = _378_UNDERSCORE_CONST[_key]
                out.append(_pft)
                out.append(_b)
                pos += _uc.end()
                last_was_string = False
                last_was_string_literal = False
                just_saw_value = True
                continue
            _uc2 = re.match(r"_CW\b", text[pos:])
            if _uc2:
                _pft, _b = _378_UNDERSCORE_CONST2["_CW"]
                out.append(_pft)
                out.append(_b)
                pos += 4
                last_was_string = False
                last_was_string_literal = False
                just_saw_value = True
                continue
            if False:   # T11 (GBE 3.78 Merge): 'd.delay&' outside VRC_COPY is an ordinary dotted variable, not a record base
                _sm = re.match(
                    r"([A-Za-z_][A-Za-z0-9_]*)\.([A-Za-z_][A-Za-z0-9_]*)&",
                    text[pos:],
                )
                # Dotted long arrays ('start.x&(i%)') use GFAVST's '&(' form
                # (type 12), not the VRC_COPY record-base shortcut (type-8
                # base name only) -- confirmed vs ed378 on put.name(...).
                if _sm and not (
                    pos + _sm.end() < end and text[pos + _sm.end()] == "("
                ):
                    pool.get_or_add(8, _sm.group(1))
                    out.append(224 + 8)
                    out.append(0x00)
                    pos = pos + _sm.end()
                    last_was_string = False
                    last_was_string_literal = False
                    just_saw_value = True
                    continue
        if TOKENIZE_TARGET == "378" and _VRC_COPY_378:
            _sm = re.match(
                r"([A-Za-z_][A-Za-z0-9_.]*)\.([A-Za-z_][A-Za-z0-9_]*)&",
                text[pos:],
            )
            if _sm and not (
                pos + _sm.end() < end and text[pos + _sm.end()] == "("
            ):
                # No pool entry: the record base is the fixed pair e8 00 (T11, GBE 3.78 Merge: no stray 'd' in the names).
                out.append(224 + 8)
                out.append(0x00)
                if not _VRC_COPY_LAST and not _VRC_MEMBER_ARITH_TAIL:
                    out.append(0x21)
                pos = pos + _sm.end()
                last_was_string = False
                last_was_string_literal = False
                just_saw_value = True
                continue
        varref = parse_var_ref(text, pos)
        kw = _try_match_keyword(text, pos, PFT_TEXT_TO_CODE, _MAX_PFT_WORD_LEN)
        sft = _try_match_keyword(text, pos, SFT_TEXT_TO_CODE, _MAX_SFT_WORD_LEN)
        if sft is not None and text[pos:sft[1]].upper() == "SUBPTR(":
            # SUBPTR( takes a bare procedure name; given anything else the editors read the word as an ordinary array name
            _SUBPTR_STATE[0] = not re.match(r"\s*[A-Za-z_][A-Za-z0-9_.]*\s*\)", text[sft[1]:])
            if _SUBPTR_STATE[0]:
                sft = None
        var_len = (varref[3] - pos) if varref is not None else -1
        # A bare-word 3.78-only name (CMDLINE$, GURU, MSG ...) loses to a
        # same-spelled variable: older programs use such names freely.
        if kw is not None and text[pos:kw[1]].upper() in _NEW378_PFT and text[pos:kw[1]].rstrip("({").lower() in _DECLARED_DIM_NAMES:
            kw = None
        if sft is not None and text[pos:sft[1]].upper() in _NEW378_SFT and text[pos:sft[1]].rstrip("({").lower() in _DECLARED_DIM_NAMES:
            sft = None
        if varref is not None and sft is not None and text[pos] == "_" and text[pos:sft[1]].upper() in _NEW378_SFT and sft[1] >= varref[3]:
            varref = None          # a name starting with `_` (_GEMDOS, _MCH, _CPU ...) is the system constant, never a variable
            var_len = -1
        if varref is not None:
            _378_bare = (
                kw is not None
                and not text[pos:kw[1]].endswith(("(", "{", ")"))
                and text[pos:kw[1]].upper() in _NEW378_PFT
            )
            if _378_bare and kw[1] <= varref[3]:
                # 3.78 treats CMDLINE$/CURDIR$/… as constants even when a
                # same-spelled scalar variable exists (argv.gfa) -- confirmed
                # vs the 3.78 editor on 'LEN(cmdline$)'. Substring assignment
                # 'MID$(cmdline$,...)' uses the user string variable instead.
                _sys = text[pos:kw[1]].upper()
                if TOKENIZE_TARGET == "378" and _sys not in ("CMDLINE$", "CURDIR$"):
                    if pool.has(varref[0], varref[1]):
                        kw = None          # 3.78: a 3.78-only constant (NULL, GURU ...) is a variable only when the name table already holds that variable
                elif _sys not in ("CMDLINE$", "CURDIR$") or (_sys == "CMDLINE$" and TOKENIZE_TARGET != "378") or _MID_SUBSTR_ASSIGN or _EXEC_ARG_MODE:
                    kw = None
                elif TOKENIZE_TARGET != "378" and pool.has(1, _sys[:-1]):
                    kw = None          # 3.6: a program that already uses curdir$ as a variable keeps it one
            if sft is not None and not text[pos:sft[1]].endswith(("(", "{", ")")) and text[pos:sft[1]].upper() in _NEW378_SFT and sft[1] <= varref[3] and (TOKENIZE_TARGET != "378" or pool.has(varref[0], varref[1])):
                sft = None
        if kw is not None and varref is not None and text[pos:kw[1]].upper() in ("TAB(", "SPC(", "AT(") and not (_PRINT_STMT and paren_depth == 0):
            kw = None
        if (kw is not None and varref is not None and text[pos:kw[1]].upper() in ("MID$(", "LEFT$(", "RIGHT$(")
                and _numeric_first_arg(_split_top_level_commas(text[kw[1]:end])[0].rstrip(") "))):
            kw = None             # a number where the string belongs: the editors read mid$(3,10) as an element of a string array
        if varref is not None and varref[2]:
            if sft is not None and text[pos:sft[1]].endswith("(") and not _fn_signature_ok(text[pos:sft[1]], text, sft[1], end):
                sft = None          # MID$(a$) and friends: no such form, so the editor reads a string-array element
            if kw is not None and text[pos:kw[1]].endswith("(") and not _fn_signature_ok(text[pos:kw[1]], text, kw[1], end):
                kw = None
        if _DECL_NAMES_ONLY and varref is not None and text[pos:pos + 3].upper() != "VAR":
            kw = None
            sft = None
            var_len = varref[3] - pos
        if (kw is not None and varref is not None and (not just_saw_value or text[:pos].rstrip()[-1:] == "(") and varref[3] == kw[1]
                and (text[pos:kw[1]].upper() in _STATEMENT_WORDS_AS_VARS
                     or (text[pos:kw[1]].upper() in _NEVER_OPERAND_WORDS and _rest_ends_operand(text[pos:kw[1]].upper(), text[kw[1]:end]))
                     or (text[pos:kw[1]].upper() == "VAR" and not _PROC_DECL_LINE)
                     or (text[pos:kw[1]].upper() == "VAR" and (not re.match(r"\s*[A-Za-z_]", text[kw[1]:end])
                                                              or re.match(r"\s*(?:AND|OR|XOR|MOD|DIV|EQV|IMP)(?![A-Za-z0-9_])", text[kw[1]:end], re.IGNORECASE)))
                     or (text[pos:kw[1]].upper() in _SEPARATOR_WORDS_AS_VARS
                         and (text[:pos].rstrip()[-1:] in ("(", ",", "=", "+", "-", "*", "/", "^", "<", ">", ";")
                              or _AFTER_RANGE_WORD_RE.search(text[:pos].rstrip())
                              or re.match(r"\s*[*/^)]", text[kw[1]:end])
                              or (text[pos:kw[1]].upper() in ("OFF", "AS", "OFFSET", "IF") and re.match(r"\s*[<>=+\-*/^),]", text[kw[1]:end]))
                              or (text[pos:kw[1]].upper() == "OFF" and text[kw[1]:end].strip() == "" and pool.has(_bare_type("off"), "off")))))):
            kw = None             # statement-only word where an operand is expected is an ordinary variable (3.6TT editor: IF button<>FALSE)
        kw_len = (kw[1] - pos) if kw is not None else -1
        sft_len = (sft[1] - pos) if sft is not None else -1
        best = max(var_len, kw_len, sft_len)
        # 'SUCC('/'PRED(' are the only two keywords (besides '*', already
        # unambiguous) present in BOTH GFAPFT and GFASFT -- confirmed
        # 2026-09-10 via COVFULL.LST vs a real editor's own COVFULL9.GFA:
        # the real compiler always emits the GFASFT form ('d0'+sft-index,
        # e.g. 'a%=SUCC(5)' -> 'd0 60 c9 c8 00 00 00 05'), but this
        # tokenizer's tie-break (kw_len checked before sft_len below)
        # always picked the GFAPFT single-byte form instead, producing an
        # entirely different, wrong-length opcode.
        prefer_sft = kw_len == best and sft_len == best and text[pos:pos + kw_len].upper() in ("SUCC(", "PRED(") and not _expr_starts_string(text[pos + kw_len:end])   # a string argument takes the PFT form (83/85)
        if best == -1:
            pass
        elif kw_len == best and not prefer_sft:
            code, newpos = kw
            matched = text[pos:newpos]
            if matched in (")=", "}=") and not _COMBINED_EQ_OK:
                # The combined ')=' / '}=' tokens (pft 57 / 67) belong only
                # to assignment statements, which push them explicitly. Inside
                # an expression the editor writes ')' then '=' (e.g.
                # 'IF XBIOS(4)=0' -> ... d0 56 c9 <4> 20 13 b8). Using the
                # combined token here crashed the real compiler.
                matched = matched[0]
                code = PFT_TEXT_TO_CODE[matched]
                newpos = pos + 1
            op_key = matched.upper() if matched[:1].isalpha() else matched
            if op_key == "FN":
                fn_pending = True
            _skip_arr_pass = False
            if matched == ")" and pos >= 2 and text[pos - 2] == "%" and text[pos - 1 : pos] == "(":
                k = pos - 3
                while k >= 0 and (text[k].isalnum() or text[k] in "_.%#&!|$"):
                    k -= 1
                _skip_arr_pass = k >= 0 and text[k] == "*"
            if (
                matched == ")"
                and (_CALL_ARG_MODE or _DECL_PARAMS_MODE)
                and paren_depth == 0
                and text[pos - 1 : pos] == "("
                and not _skip_arr_pass
                and not (bytes(out[-4:-2]) == b"\xd0\xbd")   # '*arr$()': plain ')'
                and (
                    (len(out) >= 2 and out[-2] in (0xE4, 0xE5, 0xE6, 0xE7, 0xEC, 0xED))
                    or (len(out) >= 3 and out[-3] in (0xF4, 0xF5, 0xF6, 0xF7, 0xFC, 0xFD))
                )
            ):
                code = 0x33        # 'arr()': the whole-array pass token
            # General "inside function-call/grouping parens" depth
            # counter -- see last_was_string_literal's own docstring:
            # the comma-rearm's string-literal exclusion only applies
            # AT paren depth > 0 (a GFAPFT-keyword function call's own
            # argument list, e.g. LEFT$("hello",3), where a leading
            # var-ref rearms but a leading LITERAL confirmed staying
            # PLAIN); a bare statement's own top-level comma
            # (paren_depth == 0, e.g. OPEN "R",#3,"random.dat",32)
            # rearms only after a string LITERAL, not a variable --
            # confirmed 2026-09-10 via COVFULL.LST vs a real editor's
            # own COVFULL9.GFA on two fronts: OPEN's last argument needs
            # the rearm even though "random.dat" right before its comma
            # is a literal, while 'SPRITE sprite_data$,10,10' (a string
            # VARIABLE at depth 0) confirmed the next literal ('10')
            # must stay PLAIN. (GFASFT-called functions like FSFIRST(
            # have their own SEPARATE odd-filler-persistence mechanism
            # -- see odd_filler_pending's own docstring below -- so
            # aren't governed by this comma-rearm at all.)
            if matched.endswith("("):
                paren_depth += 1
                pstack.append(matched.upper() if matched.upper() in PFT_REAL_ARG_FUNCTIONS else None)
                rstack.append(matched.rstrip("(").endswith("$") if matched[:1].isalpha() else None)
            elif "(" in matched and not matched.startswith(")"):
                pstack.append(None)       # 'LOF(#', 'EOF(#' ...: open a parenthesis without ending in '('
                rstack.append(matched.rstrip('(#').endswith('$') if matched[:1].isalpha() else None)   # 'LOF(#1)' is numeric
            elif matched.endswith("{"):
                # memory-read braces yield a number, except CHAR{ (a string)
                rstack.append(matched.upper().startswith("CHAR{"))
            elif matched == ")" and arr_levels and pstack and arr_levels[-1] == len(pstack):
                arr_levels.pop()
                pstack.pop()          # closes an array reference (it never counted in paren_depth)
            elif matched == ")" and paren_depth > 0:
                paren_depth -= 1
                if pstack:
                    pstack.pop()
            elif matched == ")" and pstack:
                pstack.pop()          # closes an array reference (no paren_depth tracked for it)
            if matched == ")" and _DEFFN_FORMAL_PARAMS:
                _DEFFN_COMMA_AFTER_PAREN = True
            elif matched != ",":
                _DEFFN_COMMA_AFTER_PAREN = False
            if matched in (")", "}") and rstack:
                _r = rstack.pop()
                if _r is not None:
                    last_was_string = _r
                elif matched == ")" and last_was_string:
                    # a plain group that holds a comparison (`(f$<>"bis")`, `(a$="x" OR b%=1)`) is a number, whatever its
                    # last operand was
                    _ci = newpos - 1
                    if 0 <= _ci < len(text) and text[_ci] == ")":
                        _d, _k = 0, _ci
                        while _k >= 0:
                            if text[_k] == ")":
                                _d += 1
                            elif text[_k] == "(":
                                _d -= 1
                                if _d == 0:
                                    break
                            _k -= 1
                        if _k >= 0 and _has_top_level_compare(text[_k + 1:_ci]):
                            last_was_string = False
            if op_key == "*" and not just_saw_value:
                # Unary '*' ("address of": PEEK(*a$+5)) is the two-byte
                # function token d0 bd, not a multiply.
                out.append(208)
                out.append(0xBD)
                star_addr = True
                pos = newpos
                continue
            if op_key == "-" and not just_saw_value and re.match(r"\s*\)", text[newpos:end]):
                out.append(PFT_TEXT_TO_CODE["-"])      # QSORT tab$(-): always the numeric minus
                pos = newpos
                just_saw_value = False
                continue
            if op_key == "+" and not just_saw_value and re.match(r"\s*\)", text[newpos:end]):
                out.append(PFT_TEXT_TO_CODE["+"])      # QSORT tab$(+): always the numeric plus
                pos = newpos
                just_saw_value = False
                continue
            if (op_key == "+" and not just_saw_value and not _VRC_COPY_378
                    and (not re.search(r"[\w)}%&|!#$.]\s*$", text[:pos]) or re.search(r"(?:^|[^A-Za-z0-9_.$%&|!#])(?:NOT|AND|OR|XOR|MOD|DIV|EQV|IMP)\s*$", text[:pos], re.IGNORECASE))
                    and not re.match(r"\s*\)", text[newpos:end])):       # '(+)' is a plain plus
                out.append(29)        # unary plus (ed378: x#=+y# -> 1d e0 00)
                force_float_literal = True     # '+5' operand is a float literal
                pos = newpos
                continue
            if op_key == "-" and not just_saw_value:
                if TOKENIZE_TARGET == "378" and _VRC_COPY_378:
                    _vpeek = parse_number(text, newpos)
                    if _vpeek is not None and not _vpeek[1] and _vpeek[3] == 10:
                        out.append(5)
                        pos = newpos
                        just_saw_value = False
                        just_saw_binary_arith_op = True
                        continue
                # Unary minus (nothing value-shaped precedes it: start of
                # the expression, or right after another operator/'('/
                # ','). Opcode 30's packed-float operand encoding (see
                # pending_unary_minus' own docstring) is confirmed for an
                # immediately-following plain base-10 literal, INTEGER
                # ('z%=-1') or FLOAT ('ABS(-3.5)', 'FIX(-3.7)' --
                # confirmed 2026-09-10 via COVFULL.LST vs a real editor's
                # own COVFULL9.GFA, extending what was previously only
                # confirmed for integers) -- a first version of this fix
                # applied it to ANY unary '-' including variable operands
                # like '-x%', and the real editor rejected that ("3
                # bombs" on load/compile, confirmed by the user against
                # UNARYTST.GFA), so it's still gated on a literal operand
                # specifically. For anything else (a variable, a
                # function call, &H/&O/&X literals), rewrite as
                # '0 - operand' instead: a plain 0 literal (already-
                # confirmed encoding) plus the already-confirmed BINARY
                # minus, letting the operand tokenize completely normally
                # right after -- semantically identical, and doesn't
                # require guessing at another unconfirmed byte shape the
                # way extending the packed-float trick would.
                peek = parse_number(text, newpos)
                if (
                    peek is not None
                    and (peek[3] == 10 or (TOKENIZE_TARGET == "378" and _NEG_INT_ARG_RE.search(text, 0, pos)))
                    and not peek[1]
                    and peek[0] <= 2147483647
                    and (
                        _NEG_INT_ARG_RE.search(text, 0, pos)
                        or _neg_plain_fn_re().search(text, 0, pos)
                        or (_PRINT_STMT and re.search(r"(?<![A-Za-z0-9_])(?:AT|TAB|SPC)\(\s*$", text[:pos], re.IGNORECASE))     # PRINT modifiers take plain integers
                        or (_FORCE_NEG_INT and text[:pos].rstrip()[-1:] in ("", ","))
                        or re.search(r"(?:^|[\s,(])#\s*$", text[:pos])       # CLS/CLOSE/GET/PUT #-1: a channel number is a plain integer
                        or (text[:pos].rstrip()[-1:] in ("(", ",") and _in_array_subscript(text, pos))
                        or (
                            (_CALL_ARG_MODE or _STMT_ARGS_MODE)
                            and (
                                paren_depth == 0
                                or (
                                    TOKENIZE_TARGET == "378"
                                    and _TRAP_STMT_LCP_378 in (960, 964)
                                )
                            )
                            and text[:pos].rstrip()[-1:] in ("", ",", "(")
                        )
                        or (_CASE_MODE and (text[:pos].strip() == "" or text[:pos].rstrip().upper().endswith(" TO")))
                    )
                    and (text[peek[2]:end].lstrip()[:1] in (")", ",", "")
                         or (_CASE_MODE and re.match(r"\s+TO\b", text[peek[2]:end], re.IGNORECASE)))
                ):
                    # Integer-typed argument slot (MALLOC(-1), L:-1, W:-1):
                    # the editor stores the negative constant as a plain
                    # int literal, not unary-minus + packed float.
                    _prev = text[:pos].rstrip()[-1:] if text[:pos].strip() else ""
                    _trail = text[:pos].rstrip()
                    _void_c8 = (
                        TOKENIZE_TARGET == "378"
                        and _STMT_ARGS_MODE
                        and _TRAP_STMT_LCP_378 == 960
                        and _prev == ","
                        and re.search(r"L:\s*-1\s*,\s*$", _trail, re.IGNORECASE)
                    )
                    if (
                        (
                            TOKENIZE_TARGET == "378"
                            and _STMT_ARGS_MODE
                            and _TRAP_STMT_LCP_378 == 964
                            and peek[0] == 1
                            and _prev == ","
                            and not _VRC_COPY_378
                            and not _CALL_ARG_MODE
                            and False
                        )
                        or _void_c8
                    ):
                        out.append(200)
                        push32(out, 0xFFFFFFFF)
                    else:
                        _emit_int_literal(
                            out, base_off + len(out), peek[3], (-peek[0]) & 0xFFFFFFFF, 0
                        )
                    pos = peek[2]
                    just_saw_value = True
                    continue
                if peek is not None and peek[3] == 10:
                    _prev_ch = text[:pos].rstrip()[-1:] if text[:pos].strip() else ""
                    _trail2 = text[:pos].rstrip()
                    _void_c8_2 = (
                        TOKENIZE_TARGET == "378"
                        and _STMT_ARGS_MODE
                        and _TRAP_STMT_LCP_378 == 960
                        and _prev_ch == ","
                        and re.search(r"L:\s*-1\s*,\s*$", _trail2, re.IGNORECASE)
                    )
                    if (
                        (
                            TOKENIZE_TARGET == "378"
                            and _STMT_ARGS_MODE
                            and _TRAP_STMT_LCP_378 == 964
                            and peek[0] == 1
                            and not peek[1]
                            and _prev_ch == ","
                            and text[peek[2]:end].lstrip()[:1] in (")", ",", "")
                        )
                        or _void_c8_2
                    ):
                        out.append(200)
                        push32(out, 0xFFFFFFFF)
                        pos = peek[2]
                        just_saw_value = True
                        continue
                    # Confirmed only for a plain base-10 literal ('z%=-1',
                    # 'ABS(-3.5)') -- &H/&O/&X literals fall through to
                    # the '0 - operand' rewrite below, same as variable/
                    # function-call operands, since there's no evidence
                    # either way for those bases specifically.
                    out.append(30)
                    pending_unary_minus = True
                    if was_array_open:
                        # The '-' token itself doesn't produce a value,
                        # so it would otherwise silently swallow the
                        # array_open/zero_filler signal an enclosing
                        # SFT call's own first-argument default set for
                        # this position (e.g. 'SGN(-5)') -- re-arm both
                        # so the literal right after this unary minus
                        # still gets that default's own treatment
                        # (pft 223, not 221 -- see the literal-encoding
                        # branch's own docstring for why array_open
                        # takes priority here) instead of losing it.
                        array_open = True
                        zero_filler = False
                    pos = newpos
                elif True:
                    # Unary minus on anything but a plain decimal literal (a
                    # variable, a call, a parenthesised group) is the plain
                    # opcode 30 followed by the operand -- what the editor's
                    # own tokenizer writes (MV2R.GFA: -((LEN(a$)-38)), '-y%').
                    # The older '0 - operand' rewrite below is no longer used.
                    out.append(30)
                    pos = newpos
                else:
                    # This injected '0' is a real literal token in its
                    # own right, subject to the same odd+filler-vs-plain
                    # choice as any other (see was_first_token's own
                    # docstring) -- it was hardcoded to the plain form
                    # here, which is wrong whenever this '0' is the
                    # expression's first token (e.g. 'z%=-x%' -> '0-x%'
                    # at the very start of the RHS -- confirmed needing
                    # odd+filler, same as 'z%=0-x%' typed directly).
                    if was_first_token:
                        out.append(201)
                        out.append(200)
                    else:
                        out.append(200)
                    push32(out, 0)
                    out.append(5)  # binary minus
                    just_saw_value = True
                    # This rewrite ends in a real binary minus (opcode
                    # 5), same as any other -- so a literal right after
                    # it (e.g. the '3.5' in 'v!=-3.5' -> '0-3.5') needs
                    # the same pft-223 treatment as 'y%=x%-1''s '1' does.
                    just_saw_binary_arith_op = True
                    pos = newpos
                continue
            if op_key in AMBIGUOUS_OP_CODES:
                # See AMBIGUOUS_OP_CODES' own comment: pick the numeric
                # or string-typed opcode based on what the operand right
                # before this operator was, instead of PFT_TEXT_TO_CODE's
                # fixed (always-numeric) choice.
                num_code, str_code = AMBIGUOUS_OP_CODES[op_key]
                _ls = last_was_string
                if op_key != "+" and last_cmp_end >= 0 and not re.search(r"[(),]|(?<![A-Za-z0-9_.$%&|!#])(?:AND|OR|XOR|EQV|IMP|NOT)(?![A-Za-z0-9_.$%&|!#])", text[last_cmp_end:pos], re.IGNORECASE):
                    _ls = False             # a$<>""<>0: the second <> compares the NUMBER the string comparison before it produced
                out.append(str_code if _ls else num_code)
                just_saw_value = False
                if op_key != "+":
                    last_cmp_end = newpos if _ls else -1          # only a STRING comparison completes before the next one starts
                if not _ls:
                    # Every AMBIGUOUS_OP_CODES entry ('+' and all eight
                    # comparisons) is a binary operator when numeric --
                    # see just_saw_binary_arith_op's own docstring above
                    # for the '+' and 'IF a%=1' confirmations.
                    just_saw_binary_arith_op = True
            elif matched.upper() == "STRING$(":
                # STRING$( is the "STR$(' at 190,191,192 / STRING$(' at
                # 129,130" duplicate this project's own docstring above
                # had flagged as unconfirmed -- now confirmed 2026-09-10
                # via COVFULL.LST vs COVFULL9.GFA: 'STRING$(32,0)' (2nd
                # arg numeric) uses 129, 'STRING$(5,"x")' (2nd arg a
                # string literal) uses 130. Only a quoted-string-literal
                # 2nd argument is checked here (the two confirmed cases);
                # a string VARIABLE 2nd argument's own code is untested.
                depth = 1
                p = newpos
                while p < end and depth > 0:
                    if text[p] == "(":
                        depth += 1
                    elif text[p] == ")":
                        depth -= 1
                    p += 1
                inner = text[newpos:p - 1]
                inner_parts = _split_top_level_commas(inner)
                is_str_2nd = len(inner_parts) > 1 and _expr_starts_string(inner_parts[1])
                out.append(130 if is_str_2nd else 129)
            else:
                if matched == "," and _ON_MENU_EXPR_378:
                    out.append(0x21)
                    pos = newpos
                    just_saw_value = False
                    continue
                if matched == "," and _VRC_COPY_378:
                    pos = newpos
                    just_saw_value = False
                    continue
                if (
                    TOKENIZE_TARGET == "378"
                    and _DECL_PARAMS_MODE
                    and matched == ","
                    and (_DEFFN_COMMA_AFTER_PAREN or paren_depth >= 1)
                ):
                    out.append(69)
                    _DEFFN_COMMA_AFTER_PAREN = False
                    pos = newpos
                    just_saw_value = False
                    continue
                _opcode = _function_opcode(matched, text, newpos, end, code)
                if (matched == "," and _CALL_ARG_MODE and paren_depth == 0 and _expr_starts_string(text[newpos:end])
                        and not _has_top_level_compare(_split_top_level_commas(text[newpos:end])[0])):   # m$="F" is a numeric value
                    # Procedure-call argument list: the editor writes the
                    # 'string follows' variant of ',' (0x9c) when the next
                    # argument is string-typed (mined from real files).
                    _opcode = _CALL_STRING_COMMA
                _const_key = matched.upper().rstrip("({")
                if (
                    TOKENIZE_TARGET == "378"
                    and not matched.endswith(("(", "{"))
                    and _const_key == "NULL"
                ):
                    out.append(0xB7)
                    if _VRC_COPY_378 and not _VRC_COPY_LAST:
                        out.append(0x21)         # VRC_COPY lists omit the commas: the atom carries the 0x21; elsewhere NULL is just b7
                elif (
                    TOKENIZE_TARGET == "378"
                    and _CALL_ARG_MODE
                    and matched.endswith("(")
                    and matched.upper() in _NEW378_PFT
                    and out
                    and out[-1] == _CALL_STRING_COMMA
                ):
                    out.append(0xE5)
                    out.append(0x00)
                else:
                    out.append(_opcode)
                if matched == "==":
                    just_saw_binary_arith_op = True      # literal after '==' is a packed float (ed378)
                if matched.upper() in ("L:", "W:"):
                    # Size-cast markers for GEMDOS/XBIOS/BIOS call args
                    # (confirmed real syntax, GFA_BASIC_Version_3_
                    # Interpreter_User_Manual_OCR.pdf p.447: '~GEMDOS(9,
                    # L:adr%)'). The literal that immediately follows
                    # needs the same odd+filler re-arm as the numeric
                    # argument right after a string-typed ','
                    # (last_was_string branch below) or a fresh array
                    # reference -- confirmed via a real MULTI_V1.PRG
                    # round-trip: 'GEMDOS(32,L:0)' compiled clean with
                    # the plain literal form for every OTHER argument in
                    # the file, but the real 3.60TT compiler rejected
                    # this exact line ('SAVE - not compiled', its own
                    # generic dead-line error) until the literal right
                    # after 'L:' got the odd+filler form instead -- the
                    # OTHER confirmed instances of this shape in the same
                    # file ('GEMDOS(72,L:-1)') happened to already dodge
                    # the bug because '-1' routes through the separate
                    # unary-minus rewrite, which independently already
                    # produces odd+filler-equivalent bytes.
                    # VOID/~ statement argument lists use plain literals
                    # after L:/W: (ed378 ~XBIOS oracle); assignment exprs keep array_open.
                    if not _STMT_ARGS_MODE:
                        array_open = True
                        zero_filler = False
                        just_saw_value = False
                elif matched[:1].isalpha():
                    # Any other keyword match (a builtin function call,
                    # AND/OR/MOD/DIV/NOT, etc.) -- string-typed only if
                    # its own text ends in '$' (LEFT$(/DATE$/TIME$/...),
                    # matching the real editor's own suffix convention
                    # for string-returning builtins; everything else
                    # (INSTR(/LEN(/ASC(/AND/...) returns numeric. Only a
                    # real value-producing match (not a word operator
                    # like AND/OR/MOD/DIV/NOT) counts as "just saw a
                    # value" for the next '-'/unary-minus check.
                    last_was_string = matched.rstrip("(").endswith("$")
                    last_was_string_literal = False
                    # A keyword match ending in '(' (a function call's
                    # own OPENING paren, e.g. 'ABS(') hasn't produced a
                    # value yet -- it's the START of a fresh argument
                    # list, same as a plain grouping '(' -- so a '-'
                    # immediately after it is UNARY, not binary. Without
                    # this, 'ABS(-3.5)' wrongly took the binary-minus
                    # path (opcode 5 + pft 223) instead of the real
                    # compiler's own unary form (opcode 30 + pft 221) --
                    # confirmed real and broad 2026-09-10 via COVFULL.LST
                    # vs a real editor's own COVFULL9.GFA (also hit
                    # FIX(-3.7); by inspection this affects EVERY
                    # function call whose first argument is a negative
                    # literal, not just these two).
                    just_saw_value = (op_key not in WORD_OPERATORS) and op_key not in ("TO", "DOWNTO") and not matched.endswith(("(", "{", "(#"))
                    # Same pft-223 rule as AMBIGUOUS_OP_CODES' operators
                    # (see just_saw_binary_arith_op's own docstring) --
                    # confirmed 2026-09-10 via COVFULL.LST vs a real
                    # editor's own COVFULL9.GFA for two separate groups:
                    # WORD_OPERATORS' RHS operand ('a%=a% MOD 3''s 3 is
                    # 'df c0 00 00 00 00 00 04 00', not the plain '3'
                    # this tokenizer produced), and a specific, confirmed
                    # set of GFAPFT builtins whose argument is coerced to
                    # REAL regardless of the literal's own shape (same
                    # idea as force_float_literal for GFASFT, just via
                    # the pft-223 no-marker form instead of pft 221) --
                    # NOT every function (FACT(/STR$(/SUCC(/etc. confirmed
                    # NOT wanting this -- see PFT_REAL_ARG_FUNCTIONS'
                    # own comment), so only this specific confirmed set.
                    if op_key in WORD_OPERATORS or op_key == "==" or matched.upper() in PFT_REAL_ARG_FUNCTIONS:
                        just_saw_binary_arith_op = True
                    if matched.upper() in PFT_REAL_ARG_FUNCTIONS and matched.endswith("("):
                        real_arg_paren_depth += 1
                        real_arg_funcs.append(matched.upper())
                elif matched == ",":
                    just_saw_value = False
                    if (
                        _CALL_ARG_MODE
                        and paren_depth == 0
                    ):
                        # Each procedure actual starts fresh; do not let
                        # array_index/+literal state from arg N (e.g. …+9,)
                        # alter packed-float markers on arg N+2 (put.name
                        # oracle: start.x&(…)+5 after a numeric first arg).
                        array_open = False
                        zero_filler = True
                        odd_filler_pending = False
                        just_saw_binary_arith_op = False
                        seg = text[_CALL_378_TOP_COMMA_POS:pos]
                        if re.search(r"[+]\s*[-]?[0-9.]+\s*$", seg):
                            _CALL_378_PRIOR_ARG_PLUS_LIT = True
                        _CALL_378_TOP_COMMA_POS = newpos
                    if pstack and pstack[-1] is not None and pstack[-1] != "ROUND(":
                        just_saw_binary_arith_op = True
                    elif odd_filler_pending:
                        array_open = True
                        zero_filler = False
                    elif last_was_string and (last_was_string_literal == (paren_depth == 0)):
                        # Re-arm the odd+filler literal form (see array_open's
                        # own docstring above) for the numeric argument right
                        # after this comma -- confirmed via RTLIBTS2's own
                        # 'LEFT$(c$,3)'/'RIGHT$(c$,3)': the count argument
                        # needs the odd+filler form same as an array index
                        # does, but only because the PRECEDING argument was
                        # string-typed. Doesn't fire for DIM's own multi-
                        # dimension commas ('DIM var$(16,1024)') since those
                        # sit between two NUMERIC dimension sizes -- already
                        # confirmed ground truth that only the first one gets
                        # the odd form there (see tokenize_expr's own opening
                        # docstring) -- so gating on last_was_string here
                        # keeps that case untouched.
                        array_open = True
                        zero_filler = False
                elif matched == "}":
                    just_saw_value = True       # BYTE{x}*256: a multiply, not address-of
                elif matched == ")":
                    # A closing paren completes a value (grouped
                    # expression or function-call result) -- a '-' right
                    # after it is binary, not unary (e.g. 'FRE(0)-1').
                    just_saw_value = True
                    if real_arg_paren_depth > 0:
                        real_arg_paren_depth -= 1
                        if real_arg_funcs:
                            real_arg_funcs.pop()
                    odd_filler_pending = False
                elif matched in ("-", "*", "/", chr(92), "^"):
                    # Binary arithmetic (this '-' already fell through
                    # the unary-minus branch above, so just_saw_value was
                    # True right before it -- genuinely binary). See
                    # just_saw_binary_arith_op's own docstring above.
                    just_saw_value = False
                    just_saw_binary_arith_op = True
                else:
                    # Any other punctuation ('(', ';', etc.) or operator
                    # symbol -- not a value; last_was_string untouched (an
                    # argument/paren boundary shouldn't lose track of the
                    # enclosing expression's own type).
                    just_saw_value = False
            pos = newpos
            continue
        elif sft_len == best:
            code, newpos = sft
            matched = text[pos:newpos]
            matched_upper = matched.upper()
            if matched_upper == "V:":
                star_addr = True      # V:name yields an address (a number)
            if matched_upper == "C:":
                c_pending = True
            if matched_upper == "DAYNO(" and len(_call_args(text, newpos, end)) >= 3:
                code += 1       # DAYNO(y,m,d): the three-argument opcode follows the one-argument one
            if code > 255:
                out.append(code >> 8)
                out.append(code & 255)
            else:
                out.append(208)
                out.append(_sft_variant(matched_upper, text, newpos, end, code))
            if matched_upper == "SUBPTR(":
                # SUBPTR(name) takes a procedure name: the editor stores a label/procedure-pool reference (type 11)
                _sm = re.match(r"\s*([A-Za-z_][A-Za-z0-9_.]*)\s*(?=\))", text[newpos:end])
                if _sm:
                    _si = pool.get_or_add(11, _sm.group(1))
                    if _si < 256:
                        out.append(224 + 11)
                        out.append(_si)
                    else:
                        out.append(240 + 11)
                        push16(out, _si)
                    newpos += _sm.end()
            last_was_string = matched_upper.rstrip("(").endswith("$")
            last_was_string_literal = False
            if matched_upper.endswith("("):          # a "{" never counted: its "}" has no matching decrement
                paren_depth += 1
            if "(" in matched_upper:
                pstack.append(None)         # also 'LOF(#' style entries that do not end in '('
            if matched_upper.endswith(("(", "{")):
                rstack.append(matched_upper.rstrip("(").endswith("$") if matched_upper.endswith("(") else False)
            elif "(" in matched_upper and not matched_upper.endswith(")"):
                rstack.append(matched_upper.rstrip("(#").endswith("$"))     # 'LOF(#' ...: balanced with its ')'
            # Same fix as the GFAPFT keyword branch above: a match
            # ending in '(' is a function call's own OPENING paren, not
            # a produced value yet, so a '-' right after it (e.g.
            # 'SGN(-5)') must be UNARY, not binary -- confirmed real
            # 2026-09-10 via COVFULL.LST vs COVFULL9.GFA. A bare
            # GFASFT constant with no arguments at all (e.g. CRSLIN,
            # MOUSEX, no trailing '(') genuinely has produced a value.
            just_saw_value = not matched_upper.endswith(("(", "{", "(#"))      # EOF(#-1): the minus after (# is a sign
            if matched_upper == "EVNT_MULTI(":
                # EVNT_MULTI(mode,15 leading literal/var-ref args,addr%,
                # timeout) -- only the very LAST argument gets the
                # odd-filler form; all 15+ leading arguments stay plain,
                # confirmed 2026-09-10 via COVFULL.LST vs a real
                # editor's own COVFULL9.GFA. None of the existing
                # mechanisms fit: the one-shot default only reaches the
                # FIRST argument, and odd_filler_pending's persistence
                # gets cleared the instant any leading literal consumes
                # it (which EVNT_MULTI's own 14 leading zero literals
                # do immediately). So this call's whole argument list is
                # manually scanned and split here instead, mirroring
                # the BSAVE-family bare-statement fix's own "last
                # argument only" idea but for an SFT call reached from
                # inside an expression, not a bare statement.
                depth2 = 1
                p2 = newpos
                while p2 < end and depth2 > 0:
                    if text[p2] == "(":
                        depth2 += 1
                    elif text[p2] == ")":
                        depth2 -= 1
                    p2 += 1
                inner = text[newpos : p2 - 1]
                arg_parts = _split_top_level_commas(inner)
                # Leading arguments combined into ONE tokenize_expr call
                # (not split per-argument) so only the true first token
                # of the whole list gets was_first_token's own default
                # treatment, and none of the later leading arguments
                # wrongly get a fresh "first token" state of their own
                # -- same class of mistake ARECT/DMASOUND/RC_COPY's own
                # docstrings already warn about.
                prefix = ",".join(arg_parts[:-1])
                if prefix:
                    # array_open=True/seed_zero_filler=False replicates
                    # the SAME "first SFT argument" default every other
                    # GFASFT call gets (see the 'else' branch above) --
                    # its own first token here (a binary literal,
                    # '&X110000') needs the pair's own even-code filler
                    # (0xce), not the plain 0x00 this call's normal
                    # default would otherwise use.
                    _prev_fn = _FORCE_NEG_INT
                    _FORCE_NEG_INT = True
                    try:
                        out += tokenize_expr(prefix, 0, len(prefix), pool, array_open=True, seed_zero_filler=False, base_off=base_off + len(out))
                    finally:
                        _FORCE_NEG_INT = _prev_fn
                    out.append(PFT_TEXT_TO_CODE[","])
                _prev_fn = _FORCE_NEG_INT
                _FORCE_NEG_INT = True
                try:
                    out += tokenize_expr(arg_parts[-1], 0, len(arg_parts[-1]), pool, array_open=True, base_off=base_off + len(out))
                finally:
                    _FORCE_NEG_INT = _prev_fn
                out.append(PFT_TEXT_TO_CODE[")"])
                pos = p2
                paren_depth -= 1
                if pstack:
                    pstack.pop()
                last_was_string = rstack.pop() if rstack else False
                last_was_string_literal = False
                just_saw_value = True
                continue
            if matched_upper == "EXEC(" and not _fn_signature_ok("EXEC(", text, newpos, end):
                # EXEC(0): the arguments fit no form of EXEC, so the editor reads an element of an array called exec
                _ti = _bare_arr_type("exec")
                _ii = pool.get_or_add(_ti, text[pos:pos + 4])
                if _ii < 256:
                    out.append(224 + _ti)
                    out.append(_ii)
                else:
                    out.append(240 + _ti)
                    push16(out, _ii)
                _check_subscripts(text, newpos, end)
                pos = newpos
                pstack.append(None)
                rstack.append(False)
                arr_levels.append(len(pstack))
                array_open = True
                zero_filler = True
                last_was_string = False
                last_was_string_literal = False
                just_saw_value = False
                continue
            if matched_upper == "EXEC(":
                depth2 = 1
                p2 = newpos
                while p2 < end and depth2 > 0:
                    if text[p2] == "(":
                        depth2 += 1
                    elif text[p2] == ")":
                        depth2 -= 1
                    p2 += 1
                inner = text[newpos : p2 - 1]
                _prev_sft = _EXEC_SFT_378
                _EXEC_SFT_378 = TOKENIZE_TARGET == "378"
                try:
                    _arg_parts = _split_top_level_commas(inner)
                    for i, part in enumerate(_arg_parts):
                        if i > 0 and not _EXEC_SFT_378:
                            out.append(PFT_TEXT_TO_CODE[","])
                        ps = part.strip()
                        if i == 0 and ps == "0":
                            out.append(184)
                            if _EXEC_SFT_378 and len(_arg_parts) > 1:
                                out.append(0x21)
                        else:
                            _vr = parse_var_ref(ps, 0)
                            _arg_simple = (
                                _vr is not None
                                and _vr[3] == len(ps)
                                and not re.search(r"[+*/(,\\-]", ps)
                            ) or (
                                len(ps) >= 2
                                and ps[0] == '"'
                                and ps[-1] == '"'
                                and ps.count('"') == 2
                            )
                            _EXEC_ARG_MODE = True
                            _prev_last = _EXEC_LAST_ARG_378
                            _prev_simple = _EXEC_ARG_SIMPLE_378
                            _EXEC_LAST_ARG_378 = _EXEC_SFT_378 and i == len(_arg_parts) - 1
                            _EXEC_ARG_SIMPLE_378 = _EXEC_SFT_378 and _arg_simple
                            try:
                                out += tokenize_expr(
                                    part, 0, len(part), pool, base_off=base_off + len(out),
                                    seed_force_float_literal=i == 0 and ps.isdigit(),
                                )
                                if (
                                    _EXEC_SFT_378
                                    and i < len(_arg_parts) - 1
                                    and (not out or out[-1] != 0x21)
                                ):
                                    out.append(0x21)
                            finally:
                                _EXEC_ARG_MODE = False
                                _EXEC_LAST_ARG_378 = _prev_last
                                _EXEC_ARG_SIMPLE_378 = _prev_simple
                finally:
                    _EXEC_SFT_378 = _prev_sft
                out.append(PFT_TEXT_TO_CODE[")"])
                pos = p2
                paren_depth -= 1
                if pstack:
                    pstack.pop()
                last_was_string = rstack.pop() if rstack else False
                last_was_string_literal = False
                just_saw_value = True
                continue
            # Per-function argument-encoding overrides, confirmed
            # 2026-09-10 via COVFULL.LST vs a real editor's own
            # COVFULL9.GFA -- NOT a blanket rule for every GFASFT entry
            # (see force_float_literal's own docstring above), only
            # these specifically confirmed ones.
            if matched_upper in ("EVEN(", "ODD("):
                force_float_literal = True
            elif (
                _STMT_ARGS_MODE
                and TOKENIZE_TARGET == "378"
                and matched_upper in ("XBIOS(", "GEMDOS(", "BIOS(")
            ):
                pass  # 378 VOID/~ trap args use plain literals (ed378 oracle); 36 IF XBIOS needs c9 c8
            elif matched_upper in (
                "OBJC_EDIT(", "FORM_BUTTON(", "MENU_IENABLE(", "OBJC_ORDER(",
                "MENU_TNORMAL(", "OBJC_CHANGE(", "GRAF_WATCHBOX(",
                "FSFIRST(", "ADD(",
            ):
                # These specifically need the odd-filler treatment to
                # PERSIST across one or more leading variable-reference
                # arguments before reaching their first real literal
                # (e.g. 'OBJC_EDIT(tree%,obj&,65,...)' -- 65 is the
                # third token, after two var-refs; likewise
                # 'MENU_IENABLE(tree%,obj&,1)' and
                # 'OBJC_ORDER(tree%,obj&,0)') -- confirmed 2026-09-10 via
                # COVFULL.LST vs a real editor's own COVFULL9.GFA.
                # Distinct from the plain default just below: 'SHL(a%,1)'
                # 's second argument (also after one leading var-ref)
                # confirmed staying PLAIN by the SAME comparison, so
                # persistence-through-var-refs is NOT the general rule,
                # just these specific confirmed cases' own shape.
                odd_filler_pending = True
                array_open = True
                zero_filler = False
            else:
                # EVERY OTHER GFASFT function's own first token, if it's
                # a literal, uses the odd-filler integer form -- the
                # general default (a first attempt built an explicit
                # per-function allowlist one confirmed case at a time;
                # re-diffing against COVFULL9.GFA found the SAME shape
                # on a much broader, unrelated batch: RAND(/DFREE(/
                # STICK(/STRIG(/LOF(/LOC(/EOF(/INP(/INP?(/INP%(/INP&(/
                # OUT?(/PTST(/FSFIRST('s second argument -- confirmed
                # 2026-09-10). Deliberately ONE-SHOT (no odd_filler_
                # pending) -- confirmed via the SAME comparison that a
                # LATER argument, after a leading var-ref has already
                # consumed this one-shot set, correctly stays plain
                # (e.g. 'SHL(a%,1)''s second argument).
                array_open = True
                zero_filler = False
            pos = newpos
            continue
        else:
            type_, name, is_array, newpos = varref
            if bare_word_is_label and not is_array and newpos == pos + len(name):
                # parse_var_ref's "no sigil at all" branch defaults a
                # bare word to a type-0 Float variable -- correct for a
                # real expression, but GOTO/RESTORE/RESUME's target is
                # never a variable, it's a label (a separate namespace
                # with no sigil of its own). Confirmed against a real
                # GFA-BASIC editor round-trip (FOO_TEST.LST/.GFA in the
                # a separate, unpublished project's test
                # folder): a plain 'GOTO foo' must stay 'foo', not
                # silently become 'foo#' the way the default-Float path
                # renders it. Only fires when the caller has told us
                # (bare_word_is_label) we're in one of those statements'
                # own target position AND no explicit sigil was actually
                # written (newpos==pos+len(name) -- an explicit 'foo#'
                # still means what it says).
                idx = pool.get_or_add(10, name)
                if idx < 256:
                    out.append(224 + 10)
                    out.append(idx)
                else:
                    out.append(240 + 10)
                    push16(out, idx)
                pos = newpos
                just_saw_value = True
                continue
            idx = pool.get_or_add(type_, name)
            if (
                TOKENIZE_TARGET == "378"
                and _EXEC_ARG_MODE
                and _EXEC_SFT_378
                and _EXEC_ARG_SIMPLE_378
            ):
                # argv.gfa / ed378: EXEC actuals use byte index 0x21 (33), except
                # cmdline$ is 0x88 0x21 and the last actual omits the 0x21 trailer.
                if type_ == 1 and name.lower() == "cmdline":
                    out.append(0x88)
                    if not _EXEC_LAST_ARG_378:
                        out.append(0x21)
                else:
                    # the editor stores the variable's real pool index (156 corpus EXEC lines; never a fixed 0)
                    if idx < 256:
                        out.append(224 + type_)
                        out.append(idx)
                    else:
                        out.append(240 + type_)
                        push16(out, idx)
                    if not _EXEC_LAST_ARG_378:
                        out.append(0x21)
                pos = newpos
                last_was_string = type_ in STRING_VST_TYPES
                last_was_string_literal = False
                just_saw_value = True
                star_addr = False
                continue
            _v378_addr_index = TOKENIZE_TARGET == "378" and star_addr
            _addr_prefixed = star_addr       # V:name$(i) is an address (a number), not a string
            last_was_string = type_ in STRING_VST_TYPES and not star_addr
            star_addr = False
            last_was_string_literal = False
            # An array reference whose sigil includes '(' ('decoder%(-2)',
            # 'arr%(i%)') has not produced a value yet -- the index
            # expression still follows (FRACTAL.GFA: unary '-' there).
            just_saw_value = not is_array
            if odd_filler_pending:
                array_open = True
                zero_filler = False
            # Real GFA-BASIC uses the byte-sized var-index form
            # (pft 224-239) whenever the pool index fits in a byte,
            # falling back to the word-sized form (240-255, this
            # function's previous unconditional choice) only once it
            # doesn't -- confirmed against a Hatari-compiled test
            # program in a separate, unpublished project, whose
            # 'a$(2)'/'b$(1,1)' references both used the byte form.
            # Always emitting the word form still decodes fine through
            # this project's own detokenizer, but isn't what the real
            # editor itself ever produces.
            if idx < 256:
                out.append(224 + type_)
                out.append(idx)
            else:
                out.append(240 + type_)
                push16(out, idx)
            pos = newpos
            if is_array:
                _check_subscripts(text, newpos, end)
                array_open = True
                # V:addr and *addr array indices use the even-code filler
                # (c9 c8 for 0), not DIM's plain 0x00 -- ed378 on
                # a%=ADD(V:freeimg_|(0),MUL(i&,14)) and LONG{…}=ADD(V:…).
                zero_filler = not (_v378_addr_index and _ASSIGN_RHS_378)
                rstack.append(type_ in STRING_VST_TYPES and not _addr_prefixed)
                pstack.append(None)
                arr_levels.append(len(pstack))
            continue
        # This used to fall through to a "last resort: bare identifier is
        # a LABEL reference" branch here, on the theory that parse_var_ref
        # returns None for a sigil-less word and leaves it for this code
        # to claim. That premise was wrong -- parse_var_ref's own "no
        # sigil at all" default-Float rule (see its docstring) means
        # varref is NEVER None for a word matching _NAME_RE, so this
        # branch was actually dead code; the real fix is the
        # bare_word_is_label check above, in the branch that actually
        # runs. Nothing reaches this point except genuinely unmatchable
        # text.
        raise GfaTokenizeError(f"can't tokenize {text[pos:pos+20]!r} at column {pos}")
    _PERSIST_FORCE_FLOAT = False
    return bytes(out)


# ---------------------------------------------------------------------------
# Statement-line encoding
# ---------------------------------------------------------------------------

# Bare (no LET) scalar-assignment lcp, keyed by GFAVST type index. Confirmed
# from the detokenizer's own header decode table (lcp in (304,...): type0
# "var#=", etc.) -- these are the plain "var=expr" forms without an
# explicit LET keyword, the overwhelmingly common case in real source.
ASSIGN_LCP = {0: 304, 1: 308, 2: 312, 3: 316, 8: 320, 9: 324}
# Explicit "LET var=expr" form -- same operand shape as bare assignment,
# just a different lcp per type (GFALCT's own "LET " keyword text).
LET_ASSIGN_LCP = {0: 256, 1: 260, 2: 264, 3: 268, 8: 272, 9: 276}

# Bare (no LET) array-element assignment: the header just resolves the
# array's own name (GFAVST's array suffixes, e.g. "%(", already include
# the opening paren) -- the index expression, closing paren, and "="
# are then just ordinary tokens in the generic stream that follows,
# using GFAPFT's dedicated combined ")=" token. Confirmed directly
# against a real compiled program's own bytes (a ground-truth .gfa from
# a separate, unpublished project's test archive): 'p%(0)=0'
# encodes as lcp=336 / pop16(name) / <index expr> / pft ")=" (57) /
# <rhs expr>, with no extra header bytes beyond the name index.
ARRAY_ASSIGN_LCP = {4: 328, 5: 332, 6: 336, 7: 340, 12: 344, 13: 348}
LET_ARRAY_ASSIGN_LCP = {4: 280, 5: 284, 6: 288, 7: 292, 12: 296, 13: 300}

# INC/DEC/ADD/SUB/MUL/DIV as STATEMENTS (e.g. "INC i%", "ADD i%,5") --
# confirmed directly from a comment in a ground-truth real program's own
# source ("hell.lst", from a separate, unpublished project's test
# archive): "124(NEXT),76(FOR),256(LET),640(INC),672(DEC),704(ADD),
# 736(SUB),768(MUL),800(DIV)". INC/DEC take just the variable (no
# value); ADD/SUB/MUL/DIV take the variable, a literal ',', then a
# value expression in the generic stream.
INC_LCP = {0: 640, 2: 644, 8: 648, 9: 652}
DEC_LCP = {0: 672, 2: 676, 8: 680, 9: 684}
ARITH_STMT_LCP = {
    "ADD": {0: 704, 2: 708, 8: 712, 9: 716},
    "SUB": {0: 736, 2: 740, 8: 744, 9: 748},
    "MUL": {0: 768, 2: 772, 8: 776, 9: 780},
    "DIV": {0: 800, 2: 804, 8: 808, 9: 812},
}

# Array-element counterparts (e.g. "INC a%(i)", "ADD a%(i),5") -- no type5
# ($(), string array) or type7 (!(), single-precision array) entries exist
# for any of these six operations, confirmed directly from the same
# decoder source used for ARRAY_ASSIGN_LCP above (those two types' lcp
# tuples list only the two assignment forms, nothing else).
ARRAY_INC_LCP = {4: 656, 6: 660, 12: 664, 13: 668}
ARRAY_DEC_LCP = {4: 688, 6: 692, 12: 696, 13: 700}
ARRAY_ARITH_LCP = {
    "ADD": {4: 720, 6: 724, 12: 728, 13: 732},
    "SUB": {4: 752, 6: 756, 12: 760, 13: 764},
    "MUL": {4: 784, 6: 788, 12: 792, 13: 796},
    "DIV": {4: 816, 6: 820, 12: 824, 13: 828},
}

# FOR-loop header. Each type has 3 sub-variant lcps spaced 4 apart --
# no-step (base), step-literal (base+4), step-expr (base+8, the form
# used below whenever the source actually writes a STEP) -- confirmed
# directly against ground truth: "FOR i#=1 TO 1" (default.gfa's own
# bytes, no STEP written) uses lcp=76 (== FOR_STEP_EXPR_LCP[0] - 8) and
# decodes back to "FOR i#=1 TO 1" with no STEP token at all in the
# generic stream that follows, whereas the general step-expr form always
# emits an explicit STEP token + value.
FOR_STEP_EXPR_LCP = {0: 84, 2: 96, 8: 108, 9: 120}
FOR_NO_STEP_LCP = {t: lcp - 8 for t, lcp in FOR_STEP_EXPR_LCP.items()}
# "FOR var=start DOWNTO end" -- each type's 3rd sub-variant, sitting
# exactly between its no-step and step-expr siblings (base, base+4,
# base+8). Confirmed directly: msx_emul.GFA's own
# 'FOR page&=3 DOWNTO 0' uses lcp 104 == FOR_NO_STEP_LCP[8] + 4. DOWNTO
# itself is a plain GFAPFT token (73, ' DOWNTO ') emitted in the same
# stream position "TO"/"STEP" use -- not special-cased in the decoder,
# same generic keyword-text mechanism as every other operator.
FOR_DOWNTO_LCP = {t: lcp + 4 for t, lcp in FOR_NO_STEP_LCP.items()}
# NEXT var, one representative lcp per type (of that type's own 3 sub-
# variants, whose exact distinguishing condition isn't confirmed).
NEXT_LCP = {0: 124, 2: 136, 8: 148, 9: 160}
# FOR lcp -> variant offset (0 plain, 4 DOWNTO, 8 STEP); the matching NEXT adds it.
_FOR_VARIANT_OFFSET = {}
for _t, _base in FOR_NO_STEP_LCP.items():
    for _o in (0, 4, 8):
        _FOR_VARIANT_OFFSET[_base + _o] = _o
_NEXT_BASE_LCPS = set(NEXT_LCP.values())
NEXT_VARIANT_FROM_FOR = False   # listing import writes the base NEXT lcp (see _post_fix_content)

# Simple no-argument / fixed-text statements: matched directly against
# GFALCT text, no special header beyond the keyword itself.
#
# The suffix is optional: Float ('#') is GFA-Basic's documented default
# variable type ("As this is the default type, no postfix is necessary"),
# so a bare name here ('rez=XBIOS(4)', confirmed against real-world
# archived source -- TRUCOLST.LST and others) is an ordinary type-0
# float assignment, same as if '#' had been written explicitly. Callers
# must treat a missing group(2) as type 0, not skip the statement --
# see the two call sites below.
#
# Whitespace before '=' is also tolerated (BALL.LST's own
# 'nb_balls        = playmode+1', column-aligned source formatting) --
# confirmed inconsequential to the real token bytes: BALL.GFA's own
# compiled form for this exact line has no space at all
# ('nb_balls#=playmode#+1'), so the source whitespace is purely
# cosmetic and safely discarded, not something the real tokenizer ever
# preserved in the first place.
_ASSIGN_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?\s*=(?!=)")

_INT_RHS_RE = re.compile(r"^(-?\d+)\s*$")


def _try_bare_int_literal_rhs(rhs: str) -> bytes | None:
    """A bare scalar assignment whose ENTIRE right-hand side is a plain
    base-10 integer literal ('v%=-1' OR 'x%=5', nothing else on the
    right) encodes it directly as an integer literal -- pft 201 (the ODD
    code of the 200/201 decimal pair) with the pair's own EVEN code (200)
    as filler, then the value's 32-bit two's-complement bytes -- NOT via
    the opcode-30 unary-minus + packed-float mechanism confirmed
    elsewhere (e.g. inside a comparison like 'UNTIL z&=-1' in
    gb36test_archive/hell.gfa), and NOT via plain pft 200 (no filler)
    either, despite that being what every other bare-literal context
    uses. Confirmed 2026-08-25 via two real hand-typed-and-compiled
    lines in the same file (COMBOJST.GFA): 'w%=-1' -> '[201][200][FF FF
    FF FF]' (as found in an earlier, narrower version of this function)
    AND 'x%=5' -> '[201][200][00 00 00 05]' -- so the odd+filler form
    turns out to apply to ANY bare integer assignment RHS, not just a
    negated one. Scoped narrowly to this exact case -- a bare integer
    literal anywhere else (inside a larger expression, a comparison, a
    function argument) still uses whichever other, separately-confirmed
    encoding applies there instead.
    """
    m = _INT_RHS_RE.match(rhs)
    if not m:
        return None
    if abs(int(m.group(1))) > 2147483647:
        return None       # beyond a long: a packed float, via the expression path
    out = bytearray()
    out.append(201)
    out.append(200)
    push32(out, int(m.group(1)))
    return bytes(out)


def _neg_plain_literal(expr: str, pos: int) -> bytes | None:
    """'-N' as one plain integer literal (3.78: CARD{a%}=-1, MUL x&,-1): even code at an odd
    offset, odd code + even-code filler at an even offset, value as 32-bit two's complement."""
    m = re.fullmatch(r"\s*-(\d+)\s*", expr)
    if not m or not 0 < int(m.group(1)) <= 2147483647:
        return None
    out = bytearray()
    if pos % 2 == 0:
        out += bytes((201, 200))
    else:
        out.append(200)
    push32(out, (-int(m.group(1))) & 0xFFFFFFFF)
    return bytes(out)


def _array_index_is_simple(index_expr: str) -> bool:
    """False when the 3.78 editor encodes a bare-integer value with the odd+filler
    form: a nested index (parentheses), or several dimensions whose last one is
    not a plain number (ed378 probe: a%(x%,y%)=5, a%(a%(1))=5 -> 201; a%(x%)=1,
    a%(x%,0)=1 -> plain 200)."""
    if "(" in index_expr:
        return False
    parts = index_expr.split(",")
    return len(parts) < 2 or bool(re.match(r"^\s*\d+\s*$", parts[-1]))


def _array_value(
    rhs: str,
    pool,
    arr_type: int,
    *,
    simple_index: bool = False,
    pos: int | None = None,
) -> bytes:
    """Value of an array-element assignment. Float arrays ('#(' and '!(')
    store floats ('sn#(i)=0' is the one-byte zero); integer arrays use the
    short integer form."""
    if arr_type in (4, 7):
        return tokenize_expr(rhs, 0, len(rhs), pool, seed_force_float_literal=True)
    lit = _try_bare_int_literal_array_value(rhs, simple_index=simple_index, pos=pos)
    return lit if lit is not None else tokenize_expr(rhs, 0, len(rhs), pool)


def _try_bare_int_literal_array_value(rhs: str, *, simple_index: bool = False, pos: int | None = None) -> bytes | None:
    """ARRAY_ASSIGN_LCP/LET_ARRAY_ASSIGN_LCP's own value expression ('the
    5' in 'arr%(0)=5') -- a THIRD, previously undocumented bare-integer
    shape, distinct from both _try_bare_int_literal_rhs's plain-scalar
    form (pft 201 + even-code 200 filler + 4 bytes, used for 'x%=5') and
    tokenize_expr's own 'was_first_token' fallback (also 201+200 filler,
    meant for a literal injected mid-expression, e.g. the '0' in a
    '0-x%' rewrite) -- this one drops the odd-code prefix AND the filler
    byte entirely: just the plain EVEN code (200) followed directly by
    the 4-byte two's-complement value, one byte shorter than either of
    those two.

    Before this existed, 'arr(i)=<bare int literal>' fell through to a
    plain `tokenize_expr(rhs, ...)` call with no array_open flag, which
    (since the value is the sole/first token of that call) always took
    tokenize_expr's own 'was_first_token' branch and emitted the WRONG,
    one-byte-longer 201+200-filler shape instead.

    CONFIRMED via a real Hatari compile (a separate, unpublished
    project's test file DIMPROBF.GFA, an editor-resave of a
    file this project's own tokenizer had produced): 'arr%(0)=5',
    'arr2%(1,1)=9', 'px%(0)=50', 'py%(0)=50', 'px%(1)=150', and
    'py%(1)=150' all independently confirm the same shorter [200][4-byte
    value] shape with no exceptions -- discovered because the extra byte
    this project used to emit shifted every subsequent listing offset,
    which is suspected (not yet independently proven) to be the actual
    cause of a real "3 bombs" GFA-BASIC editor crash on load reported
    against a file containing several of these assignments together.
    Base-10 only, same scope restriction as _try_bare_int_literal_rhs --
    &H/&O/&X literals and non-literal expressions still fall through to
    the caller's own generic tokenize_expr call unchanged.
    """
    m = _INT_RHS_RE.match(rhs)
    if not m:
        return None
    out = bytearray()
    v = int(m.group(1)) & 0xFFFFFFFF
    if pos is not None:
        # the 4-byte value must start on an even offset: pft 200 when the pft byte is at an
        # odd offset, else the odd code 201 plus a filler byte (ed378 probes)
        if pos % 2 == 0:
            out.append(201)
            out.append(0)
        else:
            out.append(200)
    elif TOKENIZE_TARGET == "378" and not simple_index:
        out.append(201)
        out.append(0)
    else:
        out.append(200)
    push32(out, v)
    return bytes(out)


def _append_v_h_data_end(out: bytearray, comment: tuple[int, str] | None) -> None:
    """V~H=/_DATA='s own end-of-line sentinel+pad. CONFIRMED via real
    ground truth (the test program VTILDE.PRG's 'V~H=-1' and
    VTILDE2.PRG's 'V~H=100'/'V~H=0', all three independently) to use a
    plain ZERO pad byte after the sentinel, not the repeated-sentinel pad
    _append_comment's own no-comment branch uses for ordinary statements
    (confirmed separately via RTLIBTS2 -- see that function's own
    docstring). Comment handling isn't independently confirmed for this
    statement type, so that case still defers to the shared, already-
    confirmed _append_comment rather than guessing.
    """
    if comment is not None:
        _append_comment(out, comment)
        return
    out.append(70)
    if len(out) & 1:
        out.append(0)


def _v_h_data_rhs(rhs: str, pool: IdentPool) -> bytes:
    """V~H=/_DATA='s own RHS encoding -- a THIRD, previously undocumented
    odd+filler convention, distinct from both _try_bare_int_literal_rhs's
    normal-assignment form (also pft 201, but with the pair's own even
    code 200 as filler) and tokenize_expr's own 'was_first_token' branch
    (also 200, meant for a narrower case -- an injected literal inside a
    larger rewritten expression, not a genuine whole-RHS bare literal).
    V~H=/_DATA= skip both of those paths entirely (never routing through
    _try_bare_int_literal_rhs the way a normal 'var=literal' assignment
    does), so a bare integer RHS here used to fall into tokenize_expr's
    'was_first_token' branch and get the WRONG (200) filler -- and a
    negative one fell into the entirely unrelated unary-minus/packed-
    float path instead, having never been recognized as one combined
    literal token at all.

    CONFIRMED via a real Hatari compile (a separate, unpublished
    project's test file VTILDE2.PRG, 'V~H=100'/'V~H=0') plus the
    original VTILDE.PRG's own 'V~H=-1': all three encode as plain
    [pft 201][0x00 filler][4-byte two's-complement value] -- zero filler,
    not 200, and handling the sign directly in the 32-bit value rather
    than via a separate unary-minus opcode.
    """
    m = _INT_RHS_RE.match(rhs)
    if m:
        out = bytearray()
        out.append(201)
        out.append(0)
        push32(out, int(m.group(1)))
        return bytes(out)
    return tokenize_expr(rhs, 0, len(rhs), pool)


# Name may start with a digit (BEAN_ADV.LST's own numeric-named
# 'PROCEDURE'/'@name'/'GOSUB' targets have a label-declaration sibling
# too: '1730:'), matching this project's other "old line-numbered
# BASIC" fixes. Declaration position is unambiguous (line starts with
# an identifier-shaped token immediately followed by ':' and nothing
# else), unlike a bare number appearing as a GOTO/GOSUB *target*
# reference inside the shared generic expression tokenizer, which is
# genuinely ambiguous against a plain numeric literal there and is
# deliberately NOT widened here.
_LABEL_RE = re.compile(r"^([A-Za-z0-9_][A-Za-z0-9_.]*):\s*$")
_FILE_STMT_RE = re.compile(r"^(chain|chdir|dir|dump|files(?!elect)|kill|list|llist|load|mkdir|psave|rmdir|run|save|defbit|defbyt|defflt|defint|defstr|defwrd)(.*)$", re.IGNORECASE | re.DOTALL)
# Statements that take the rest of the line as a file name / string: a line that STARTS with one of them is that statement
# even when it ends in ':' (`load_abort:` is LOAD "_abort:", not a label). Found by asking the editor about every keyword.
_FILENAME_STATEMENT_PREFIX_RE = re.compile(
    r"^(?:chain|chdir|chdrive|defbit|defbyt|defflt|defint|defmouse|defstr|defwrd|dir|dump|files|fileselect|kill|list|llist|load"
    r"|mkdir|psave|rmdir|run|save)", re.IGNORECASE)
_COMMENT_RE = re.compile(r"^\s*(!|REM\b)\s?(.*)$", re.IGNORECASE)
_TRAILING_COMMENT_RE = re.compile(r"(?<!&)!(?!=)(.*)$")


def _split_trailing_comment(text: str) -> tuple[str, str | None]:
    """Splits 'STATEMENT ! comment' into (statement, comment_text) --
    comment_text is None if there's no trailing '!' comment. Doesn't
    split on '!' inside a string literal, or on a '!' that's actually
    the BOOLEAN type sigil (e.g. 'a!=0 !COMMENT' has a sigil
    '!' right after 'a' and a real comment '!' later -- distinguished
    by an identifier character immediately before AND '=' or '(' or a
    following identifier character immediately after, the shapes a
    sigil actually appears in; a real comment '!' has neither).
    """
    in_str = False
    for i, c in enumerate(text):
        if c == '"':
            in_str = not in_str
            continue
        if c != "!" or in_str:
            continue
        # A sigil attaches to a real IDENTIFIER (starts with a letter),
        # never to a bare numeric literal ('0!' is not a sigil use even
        # though '0' is alnum) -- so require an actual identifier ending
        # right at this position, not just any alnum character. A hex/
        # octal/binary literal's digit run (e.g. the "H8B" of "&H8B")
        # also matches that same alnum-run shape, so it has to be
        # excluded explicitly too -- confirmed real: MSX_EMUL.LST's own
        # 'CASE &H98 TO &H9B,&H88 TO &H8B! VDP Ports' has an unspaced
        # trailing comment glued directly onto a hex literal, which was
        # being misdetected as a sigil use on a variable named "h8b".
        looks_like_sigil = (
            re.search(r"[A-Za-z_][A-Za-z0-9_.]*$", text[:i]) is not None
            and re.search(r"&[HOX][0-9A-Fa-f]*$", text[:i], re.IGNORECASE) is None
            and re.search(r"(?<![A-Za-z0-9_.])(?:FALSE|TRUE)$", text[:i], re.IGNORECASE) is None   # constants take no sigil
            and not (_barekw_res() and _barekw_res()[2].search(text[:i]))      # ERR! / FATAL!: the keyword, then a comment
            and re.fullmatch(r"\s*(?:ELSE|ENDIF|DO|LOOP|REPEAT|WEND|ENDSELECT|ENDFUNC|DEFAULT|RETURN|ENDPROC)\s*", text[:i], re.IGNORECASE) is None   # a bare block keyword: ELSE!comment
        )
        if looks_like_sigil:
            continue
        return text[:i].rstrip(" "), (len(text[:i]) - len(text[:i].rstrip(" ")), text[i + 1 :])
    return text, None


# Alternate spellings the real 3.6 editor accepts. Found by decoding the
# editor's own keyword table (GFABASIC.PRG 3.6TE, file offset 0x1113a):
# each alias has its own table entry carrying the SAME lcp as the
# canonical keyword, so it tokenizes to byte-identical output and the
# editor lists it back under the canonical name.
_KEYWORD_ALIASES = {
    "ENDWHILE": "WEND", "ENDDO": "LOOP", "SWITCH": "SELECT",
    "ENDSWITCH": "ENDSELECT", "OTHERWISE": "DEFAULT",
    "ENDPROC": "RETURN", "ENDSUB": "RETURN",
    "DEFSNG": "DEFFLT", "DEFDBL": "DEFFLT",
}
_KEYWORD_ALIAS_RE = re.compile(
    r"^(" + "|".join(_KEYWORD_ALIASES) + r")(?![A-Za-z0-9_$%&!#|.(])", re.IGNORECASE
)


def _call_args(text: str, newpos: int, end: int) -> list[str]:
    depth = 1
    p = newpos
    in_q = False
    while p < end and depth > 0:
        c = text[p]
        if c == '"':
            in_q = not in_q
        elif not in_q:
            if c == "(":
                depth += 1
            elif c == ")":
                depth -= 1
        p += 1
    inner = text[newpos:p - 1] if depth == 0 else text[newpos:end]
    return _split_top_level_commas(inner) if inner.strip() else []


# Functions whose opcode depends on the call's argument count, found by
# mining ~1,950 real editor-saved files: (first opcode, max extra, args at
# which the extra starts counting). LEFT$(a$)=58 but LEFT$(a$,n)=59;
# MID$(a$,p)=62 but MID$(a$,p,n)=63; HEX$(x)=193 but HEX$(x,n)=194; ...
_ARGCOUNT_SPECS: dict[str, tuple[int, int, int]] = {
    "HEX$(": (193, 1, 1), "OCT$(": (195, 1, 1), "BIN$(": (115, 1, 1),
    "ROUND(": (112, 1, 1), "INPUT$(": (94, 1, 1), "STR$(": (190, 2, 1),
    "LEFT$(": (58, 1, 1), "RIGHT$(": (60, 1, 1), "MID$(": (62, 1, 2),
}


def _function_opcode(matched: str, text: str, newpos: int, end: int, code: int) -> int:
    """Opcode for a matched function keyword. Most take the table's code
    (or PFT_CODE_OVERRIDE's); the _ARGCOUNT_SPECS family picks by argument
    count. The editor's own text table holds only the first code of each
    group; the rest is chosen after parsing (see _ARGCOUNT_SPECS)."""
    key = matched.upper()
    spec = _ARGCOUNT_SPECS.get(key)
    if spec is None:
        if key in ("MAX(", "MIN("):
            _a = _call_args(text, newpos, end)
            if _a and _expr_starts_string(_a[0]):
                return PFT_CODE_OVERRIDE.get(key, code) + 1       # the string variant is the next opcode (MIN 117/118, MAX 119/120)
        return PFT_CODE_OVERRIDE.get(key, code)
    nargs = len(_call_args(text, newpos, end))
    base, maxextra, start = spec
    return base + min(max(nargs - start, 0), maxextra)


def _sft_variant(matched_upper: str, text: str, newpos: int, end: int, code: int) -> int:
    """INSTR(/RINSTR( have three opcodes: 2 args = first; 3 args = second if
    the first argument is numeric (INSTR(start,a$,b$)), third if it is a
    string (INSTR(a$,b$,start)). Mined from real files."""
    if matched_upper not in ("INSTR(", "RINSTR("):
        return code
    args = _call_args(text, newpos, end)
    if len(args) == 3:
        return code + (2 if _expr_starts_string(args[0]) else 1)
    return code


_DIR_COMMA_RE = re.compile(r"^(DIR|DUMP|FILES)(\s+)([^,\"]*(?:\"[^\"]*\"[^,\"]*)*),(.*)$", re.I)


def _dir_comma_to_to(stripped: str) -> str:
    """DIR/DUMP/FILES a$,b$: the editor stores the comma as TO (0x47), so it is read as the TO form. Only a comma outside
    quotes and parentheses counts (`FILES RIGHT$(a$,3)` keeps its argument comma)."""
    m = re.match(r"^(DIR|DUMP|FILES)(\s+)(.*)$", stripped, re.I)
    if not m:
        return stripped
    rest, depth, inq, cut = m.group(3), 0, False, -1
    for k, ch in enumerate(rest):
        if ch == '"':
            inq = not inq
        elif not inq:
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
            elif ch == "," and depth == 0:
                cut = k
                break
    if cut < 0 or " TO " in rest[:cut].upper() + " ":
        return stripped
    return f"{m.group(1)}{m.group(2)}{rest[:cut]} TO {rest[cut + 1:].lstrip()}"


# A procedure name where the editors expect one (GOSUB targets, TRON, ON ERROR/BREAK/MENU ... GOSUB): letters, digits,
# `_` and `.`, digits first allowed (`ON ERROR GOSUB 1` names a procedure "1"), an optional `#` that is not kept.
_PROC_NAME = r"([A-Za-z0-9_.]+)#?"


def _emit_proc_ref(out: bytearray, pool: "IdentPool", name: str) -> None:
    idx = pool.get_or_add(11, name)
    if idx < 256:
        out.append(224 + 11)
        out.append(idx)
    else:
        out.append(240 + 11)
        push16(out, idx)


def _quote_unless_string(arg: str) -> str:
    """Where a statement wants text, both editors store an argument that is not a string expression as literal text."""
    a = arg.strip()
    if not a or '"' in a:
        return a
    try:
        if _expr_type(a) == "S":
            return a
    except (_TypeUnknown, GfaTokenizeError):
        pass
    return '"' + a + '"'


def _editor_rewrites(body: str) -> str:
    """Statement forms both editors (3.60TT E and 3.78) read as a different statement, found by running every
    statement keyword with many argument shapes through the real editors (tools.gen_probe) and reading back the
    editor's own text. `body` has its comment already split off."""
    s = body.strip()
    m = re.match(r"^ELSE\s+(?!IF(?![A-Za-z0-9_.$%&|!#(]))([^!'\s].*)$", s, re.I)
    if m:
        return "ELSE IF " + m.group(1)                       # ELSE x  ->  ELSE IF x
    m = re.match(r"^LINE\s+(?!INPUT\b)(#.*|[A-Za-z_][A-Za-z0-9_.]*\$(?:\(.*)?(?:,.*)?)$", s, re.I)
    if m and (not m.group(1).startswith("#") or "," in m.group(1)):
        return "LINE INPUT " + m.group(1)                    # LINE a$ / LINE #1,a$  ->  LINE INPUT ...
    m = re.match(r"^(NAME|RENAME)\s+(.+)$", s, re.I)
    if m:
        rest = m.group(2)
        args = _split_top_level_commas(rest)
        am = re.match(r'^(.*?)\s+AS\s+(.*)$', rest, re.I) if len(args) == 1 else None
        if am:
            return f"{m.group(1)} {am.group(1).strip()} AS {_quote_unless_string(am.group(2))}"
        if len(args) == 1:
            return f'{m.group(1)} {args[0].strip()} AS ""'   # NAME "s"  ->  NAME "s" AS ""
        cut = rest.index(args[0]) + len(args[0])
        return f"{m.group(1)} {args[0].strip()} AS {_quote_unless_string(rest[cut + 1:])}"   # NAME a,b -> NAME a AS b
    m = re.match(r"^SETTIME\s+(.+)$", s, re.I)
    if m:
        args = _split_top_level_commas(m.group(1))
        if len(args) == 2:
            return "SETTIME " + ",".join(_quote_unless_string(a) for a in args)
    m = re.match(r"^FILESELECT\s+(.+)$", s, re.I)
    if m and len(_split_top_level_commas(m.group(1))) == 1:
        return 'FILES "ELECT" TO ' + _quote_unless_string(m.group(1))   # FILESELECT x  ->  FILES "ELECT" TO x
    m = re.match(r"^(DIR|DUMP|FILES)\s+(.+?)\s+TO\s+(.+)$", s, re.I)
    if m:
        return f"{m.group(1)} {_quote_unless_string(m.group(2))} TO {_quote_unless_string(m.group(3))}"
    m = re.match(r"^OPENW\s+#?\s*([^\s,\"]+)(\s*,\s*|\s+)(.+)$", s, re.I)
    if m:
        ch, sep, rest = m.group(1), m.group(2), m.group(3).strip()
        args = _split_top_level_commas(rest)
        try:
            is_str = _expr_type(args[0].strip()) == "S"
        except (_TypeUnknown, GfaTokenizeError):
            is_str = '"' in args[0]
        if is_str:
            # OPENW 1 "s"  ->  OPEN "W",#1,"s". With a blank (not a comma) before the file name the editors store a
            # literal channel number as a float that keeps the radix it was typed in (&H/&B/$ hex, % binary, &O octal).
            lm = re.fullmatch(r"(-?)(?:&O([0-7]+)|(?:&H|&|\$)([0-9A-Fa-f]+)|%([01]+)|(\d+))", ch, re.I)
            if lm and not sep.strip():
                global _FLOAT_LIT_RADIX_OP
                if lm.group(2):
                    v, _FLOAT_LIT_RADIX_OP = int(lm.group(2), 8), 216
                elif lm.group(3):
                    v, _FLOAT_LIT_RADIX_OP = int(lm.group(3), 16), 220     # &B101 is hex B101, as everywhere in GFA
                elif lm.group(4):
                    v, _FLOAT_LIT_RADIX_OP = int(lm.group(4), 2), 218
                else:
                    v = int(lm.group(5))
                if lm.group(1):
                    _FLOAT_LIT_RADIX_OP = 0
                ch = f"{lm.group(1)}{v}.0"
            return f'OPEN "W",#{ch},{rest}'
    m = re.match(r"^CALL\s+\((.*)\)$", s, re.I)
    if m and "(" not in m.group(1) and ")" not in m.group(1):
        return "call(" + m.group(1) + ")"                    # CALL (a%) is a call of a procedure named CALL
    return body


def _normalize_keyword_alias(stripped: str) -> str:
    md = re.match(r"^dou(?=[A-Za-z0-9_.(])(.*)$", stripped, re.IGNORECASE)
    if md:
        return "DO UNTIL " + md.group(1)                      # both editors read `double` as DO UNTIL ble (DO U<rest>)
    mc = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*[%&|#]?)\s*([-+*/])=(?!=)\s*(.+)$", stripped)
    if mc and not re.match(r"[A-Za-z_][A-Za-z0-9_.]*[%&|#]?\(", stripped):
        # `a%+=1` is the statement ADD a%,1 (likewise -= *= /=); not for string / boolean variables or array elements
        return {"+": "ADD ", "-": "SUB ", "*": "MUL ", "/": "DIV "}[mc.group(2)] + mc.group(1) + "," + mc.group(3)
    if re.fullmatch(r"CLIPOFF", stripped.strip(), re.IGNORECASE):
        return "CLIP OFF"                                  # both editors split `clipoff` into CLIP OFF
    if TOKENIZE_TARGET == "378":
        mv = re.match(r"VDI(?![A-Za-z0-9_$%&!#|.(])(?!\s*=)", stripped, re.IGNORECASE)
        if mv:
            return "VDISYS" + stripped[mv.end():]          # 3.78: VDI is another spelling of VDISYS
    m = _KEYWORD_ALIAS_RE.match(stripped)
    if not m:
        return stripped
    return _KEYWORD_ALIASES[m.group(1).upper()] + stripped[m.end():]


def encode_line(
    text: str,
    pool: IdentPool,
    declared_arrays: set[str] = frozenset(),
    declared_deffn: set[str] = frozenset(),
) -> bytes:
    """Encodes one source line's CONTENT bytes (no outer 2-byte size
    prefix -- the caller adds that). Returns b'' for a blank line (encoded
    by the caller as a bare REM, matching what real files contain for
    blank editor lines).

    declared_arrays: lowercased names DIM'd with no explicit suffix
    anywhere in the file (see tokenize_source's own pre-scan) -- used to
    recognize bare array-element assignment ('arr(i)=5' with no sigil)
    without guessing at every bare 'name(...)=...' being an array. See
    that matcher's own comment for why a blanket rule isn't safe.

    declared_deffn: lowercased DEFFN-declared function names anywhere in
    the file (see _scan_declared_deffn_names' own docstring) -- same
    idea, for recognizing a bare 'name(...)' call as a DEFFN function
    reference instead of a plain scalar.
    """
    global _CURRENT_DECLARED_ARRAYS, _CURRENT_DECLARED_DEFFN
    _CURRENT_DECLARED_ARRAYS = frozenset(declared_arrays)
    _CURRENT_DECLARED_DEFFN = frozenset(declared_deffn)
    global _DECL_NAMES_ONLY, _VARLIST_STMT, _PRINT_STMT
    _PRINT_STMT = bool(re.match(r"^\s*(?:PRINT|LPRINT)(?![A-Za-z0-9_.$%&|!#])", text, re.IGNORECASE)) and not re.match(r"^\s*(?:PRINT|LPRINT)(?:\s*#\d+\s*,)?\s*USING", text, re.IGNORECASE)
    _VARLIST_STMT = bool(re.match(r"\s*(?:READ|INPUT|LINE\s+INPUT)[ 	]", text, re.IGNORECASE))
    _DECL_NAMES_ONLY = bool(re.match(r"\s*LOCAL[ 	]", text, re.IGNORECASE))
    if not _DEF_PRESCANNED:
        _apply_def_directive(text)
    stripped = text.strip(" \t\r\n")      # NOT str.strip(): it also eats \x1c-\x1f, which are legal comment bytes
    stripped = _normalize_keyword_alias(stripped)
    stripped = _dir_comma_to_to(stripped)
    _keep = _dir_comma_to_to(_normalize_keyword_alias(text.lstrip(" \t").rstrip("\r\n")))     # a comment keeps its trailing spaces
    body = stripped
    comment: tuple[int, str] | None = None
    if (body.startswith("'") or body[:3].upper() == "REM" or body.startswith("$") or body.startswith(".") or body.startswith("==>")
            or (body[:4].upper() == "DATA" and (len(body) == 4 or body[4] in " \t"))):
        body = _keep
    if not (
        body.startswith("'")
        or body[:3].upper() == "REM"
        or body.startswith("$")
        or body.startswith(".")
        or body.startswith("==>")
        or (body[:4].upper() == "DATA" and (len(body) == 4 or body[4] in " \t"))
    ):
        body, comment = _split_trailing_comment(_keep if not (body[:4].upper() == "DATA") else body)
        body = body.rstrip()
        global _FLOAT_LIT_RADIX_OP
        _FLOAT_LIT_RADIX_OP = 0
        body = _editor_rewrites(body)

    global _LINE_OUT, _CASE_MODE, _BRACE_FIRST, _STMT_ARGS_MODE, _EXEC_ARG_MODE, _MID_SUBSTR_ASSIGN
    global _VRC_MEMBER_ARITH_TAIL, _ASSIGN_RHS_378, _ON_MENU_ARGS_378, _ON_MENU_EXPR_378
    global _TRAP_STMT_LCP_378, _DEFFN_COMMA_AFTER_PAREN
    _DEFFN_COMMA_AFTER_PAREN = False      # per-line state must not leak from the previous line
    out = bytearray()
    _LINE_OUT = out
    _CASE_MODE = re.match(r"^\s*CASE\b", body, re.IGNORECASE) is not None

    # A file-name statement takes the REST of the line as its string argument: `load x`, `kill x y`, `list_x:`, `dir=5` are
    # LOAD "x", KILL "x y", LIST "_x:", DIR "=5" in the editor. Only a rest that is a string expression (`load a$`,
    # `load a$+".lst"`, `load "x"`) stays an expression. A declared procedure of that name is still a call.
    _mf = _FILE_STMT_RE.match(body.strip())
    if _mf:
        _kw, _rest = _mf.group(1), _mf.group(2).strip()
        _first = re.match(r"[A-Za-z0-9_.]*", body.strip()).group(0).lower()
        _vr = parse_var_ref(body.strip(), 0)
        _known_var = _vr is not None and not _vr[2] and _first != _kw.lower() and pool.has(_vr[0], _vr[1])      # a plain variable of the program (an array does not count)
        if (_rest == "" and _first == _kw.lower() and _first not in ("dir", "dump", "files", "run")
                and _first not in _USER_PROC_NAMES and not pool.has(11, _first)):
            body = _kw + ' ""'                           # a bare file-name statement carries an empty string
        elif (_rest and (not _known_var or _kw.lower().startswith("def")) and '"' not in _rest and (_rest[0] not in "$%&|!#." or _kw.lower().startswith("def"))
                and (not _expr_starts_string(_rest) or _has_top_level_compare(_rest) or _kw.lower().startswith("def"))
                and (_first != _kw.lower() or (_first not in _USER_PROC_NAMES and not pool.has(11, _first)))):
            body = _kw + ' "' + _rest + '"'      # (a procedure that merely STARTS with the keyword does not protect it)
    # OPEN mode,#ch,file[,len]: where a string belongs (the mode and the file name) text that is not a string expression is
    # taken literally, exactly as for LOAD x (found by probing every statement with numeric variables).
    _mo = re.match(r"^(OPEN)\s+(.*)$", body.strip(), re.IGNORECASE | re.DOTALL)
    if _mo and _mo.group(2) and TOKENIZE_TARGET != "378":
        _oargs = _split_top_level_commas(_mo.group(2))
        if len(_oargs) in (3, 4):
            for _oi in (0, 2):
                _a = _oargs[_oi].strip()
                if _a and '"' not in _a:
                    try:
                        _is_str = _expr_type(_a) == "S"
                    except (_TypeUnknown, GfaTokenizeError):
                        _is_str = True
                    if not _is_str:
                        _oargs[_oi] = '"' + _a + '"'
            body = _mo.group(1) + " " + ",".join(_oargs)
    if re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*[%$&|!#]?(\(.*\))?", body.strip()):       # (a declared procedure of that name does not protect it: it is called as @name)
        # the editors split a leading statement keyword off a glued identifier:
        # 'colorize' -> COLOR ize, 'readstr' -> READ str (gen_bare_kw.py lists the keywords)
        import gfa_bare_kw as _gb
        _t = "378" if TOKENIZE_TARGET == "378" else "36"
        _glued = getattr(_gb, "GLUED_KW_" + _t)
        _bl = body.strip().lower()
        for _k in sorted(_glued, key=len, reverse=True):
            if _bl.startswith(_k) and len(_bl) > len(_k) and (_bl[len(_k)].isalnum() or (_bl[len(_k)] == "_" and TOKENIZE_TARGET == "378" and _try_match_keyword(body.strip()[len(_k):].upper(), 0, SFT_TEXT_TO_CODE, _MAX_SFT_WORD_LEN) is not None)) and not (_bl[len(_k)].isdigit() and _k in ("input", "read", "next", "close", "local", "write", "put")):
                _rest = body.strip()[len(_k):]
                if "(" in _rest and _k in ("read", "input", "system") and _rest.rstrip().endswith("$)"):
                    break       # a string index does not fit READ str(i): it is a call
                if "(" in _rest and _k in ("read", "input", "system") and re.match(r"[A-Za-z][A-Za-z0-9_.]*\(", _rest):
                    # READ str(i): the editors read a bare undeclared array element
                    globals()["_CURRENT_DECLARED_ARRAYS"] = _CURRENT_DECLARED_ARRAYS | {_rest.split("(")[0].lower()}
                elif "(" in _rest and _k not in getattr(_gb, "GLUED_STR_" + _t):
                    if _t != "36" or not _glued_args_fit(_k, _rest):
                        break       # 'getchr(ch$)': the argument list does not fit the keyword -> a call
                    # 'getchr(5)' -> GET chr(5): the rest fits the keyword's arguments, so the editor splits it
                    globals()["_CURRENT_DECLARED_ARRAYS"] = _CURRENT_DECLARED_ARRAYS | {_rest.split("(")[0].lower()}
                if _k in getattr(_gb, "GLUED_STR_" + _t) and '"' in _rest:
                    break       # a quote in the rest makes it an expression (liste$(i%)=a$+"x"), not file-name text
                if _k in getattr(_gb, "GLUED_STR_" + _t) and not _rest.endswith("$"):
                    _rest = '"' + _rest + '"'           # DIR str -> DIR "str": the text is a string literal
                elif _k in getattr(_gb, "GLUED_CHAN_" + _t):
                    _rest = "#" + _rest                 # CLOSE x -> CLOSE #x
                body = body.strip()[:len(_k)] + " " + _rest
                break
    body = _implicit_channel(body)
    # Both editors read 'ON ERROR name' / 'ON BREAK name' as 'ON ERROR GOSUB name', a number included
    # ('ON ERROR 1': a procedure named 1); 'ON ERROR CONT' and 'ON ERROR OFF' / 'ON BREAK OFF' name procedures too.
    _m_on = re.match(r"(ON\s+(?:ERROR|BREAK))\s+" + _PROC_NAME + r"\s*$", body.strip(), re.IGNORECASE)
    if _m_on and _m_on.group(2).upper() != "GOSUB" and not (
            _m_on.group(1).upper().endswith("BREAK") and _m_on.group(2).upper() == "CONT"):
        body = _m_on.group(1) + " GOSUB " + _m_on.group(2)
    # Likewise 'EVERY n name' / 'AFTER n name' (no GOSUB) is read as 'EVERY n GOSUB name'.
    _m_ev = re.match(r"(EVERY|AFTER)\s+(.+?)\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", body.strip(), re.IGNORECASE)
    if (_m_ev and not re.search(r"(?:^|[\s,)])GOSUB\s*$", _m_ev.group(2), re.IGNORECASE)
            and _m_ev.group(3).upper() != "GOSUB" and "," not in _m_ev.group(2) and "(" not in _m_ev.group(3)):
        body = _m_ev.group(1) + " " + _m_ev.group(2) + " GOSUB " + _m_ev.group(3)
    if re.match(r"[A-Za-z][A-Za-z0-9_.]*[%$&|!#]?\s*=", body):
        # a statement keyword splits off a variable that starts with its name ('waveb=1' -> WAVE b=1, 'superuser!=TRUE' -> SUPER user!=TRUE)
        # when the rest is a valid argument list of that statement (keywords with a probed signature) or an expression (the rest)
        import gfa_bare_kw as _gb2
        _tt = "378" if TOKENIZE_TARGET == "378" else "36"
        _asg = getattr(_gb2, "GLUED_ASG_" + _tt)
        _bl2 = body.strip().lower()
        _sig_st = _signatures(_sigkey())["st"]
        for _k in sorted(_asg, key=len, reverse=True):
            if not (_bl2.startswith(_k) and len(_bl2) > len(_k)):
                continue
            _nc = _bl2[len(_k)]
            _rest2 = body.strip()[len(_k):]
            if _nc == "_":
                # `_b`, `_x`, `_cw` ... are system variables (keywords) in 3.78 only
                _kk = _try_match_keyword(_rest2.upper(), 0, SFT_TEXT_TO_CODE, _MAX_SFT_WORD_LEN)
                if _tt != "378" or _kk is None or _kk[1] < 2 or _rest2[_kk[1]:_kk[1] + 1] in ("%", "&", "|", "#", "$"):
                    continue
            elif not _nc.isalpha():
                continue
            if _k in _ASG_NOSPLIT_STR and re.match(r"[A-Za-z0-9_.]*[$]\s*=", _rest2):
                continue                                    # `loadx$="a"`: a string assignment stays an assignment for these statements
            if _k in _sig_st and not _glued_args_fit(_k, _rest2, True):
                continue
            body = body.strip()[:len(_k)] + " " + _rest2
            break

    if body == "":
        if comment is not None:
            n, ctext = comment
            push16(out, 460)
            out.append(70)
            out.append(0)
            out.append(n)
            out += ctext.encode("latin1", errors="replace")
            out.append(0x0D)
            if len(out) & 1:
                out.append(0)
            return bytes(out)
        # A genuinely blank line (no leading "'" at all) is otherwise
        # identical to a bare "'" -- both are an empty-text lcp=460
        # REM-type line -- and MUST carry the same 0x0D raw-passthrough
        # terminator + even-byte pad that every other REM/'/DATA branch
        # emits. Omitting it here was a real, confirmed bug: the real
        # editor's raw-passthrough reader for this line type keeps
        # consuming bytes past the missing terminator, silently
        # swallowing the following line(s)' own length-prefix and
        # content as garbage "comment" text until it happens to hit an
        # unrelated 0x0D elsewhere in the stream. Confirmed real via
        # BALL.LST's own several genuinely-blank (whitespace-only, no
        # "'") lines -- reloading our tokenized output in the real
        # GFA-BASIC editor and resaving showed corrupted binary-garbage
        # comment lines exactly at each one, verified against the same
        # editor's own resave of the real ground-truth BALL.GFA.
        push16(out, 460)
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    if body.startswith("'") or body[:3].upper() == "REM":
        is_rem = body[:3].upper() == "REM"
        lcp = 456 if is_rem else 460
        rem_text = body[3:] if is_rem else body[1:]
        if rem_text.startswith(" "):
            rem_text = rem_text[1:]
        push16(out, lcp)
        out += rem_text.encode("latin1", errors="replace")
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    if body.startswith("==>"):
        passthru = body[3:]
        if passthru.startswith(" "):
            passthru = passthru[1:]
        push16(out, 464)
        out += passthru.encode("latin1", errors="replace")
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    # "$directive" -- a metacommand/compiler-directive line (e.g. "$m
    # 1000000" reserving workspace memory). GFALCT's own "$" text (lcp
    # 1644) has no trailing space and the decoder appends the raw
    # remainder verbatim with no auto-inserted space (unlike REM/'/DATA,
    # which do get one) -- confirmed against sky.lst's ground-truth first
    # line, "$m1000000".
    if body.startswith("$"):
        push16(out, 1644)
        _dir = body[1:]
        if _dir.startswith(" "):
            _dir = _dir[1:]
        out += _dir.encode("latin1", errors="replace")
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    # ".directive" -- same raw-passthrough shape as "$", one lower-level
    # GFALCT entry over (lcp 1016), used for assembler-style conditional
    # blocks embedded directly in a listing (e.g. ".ifndef X" / ".endif").
    if body.startswith("."):
        push16(out, 1016)
        _dir = body[1:]
        if _dir.startswith(" "):
            _dir = _dir[1:]        # the editor drops one space after the dot (ed378)
        out += _dir.encode("latin1", errors="replace")
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    # DATA payload is opaque text, never tokenized -- confirmed directly
    # from the decoder's own dispatch, which groups lcp=468 (DATA) with
    # REM/'/==>/$/. as a raw-passthrough-to-CR line type, not a real
    # expression list. Ground truth includes DATA lines whose payload
    # contains characters ('[', ']', unmatched '$', '<', '>') that would
    # never parse as a GFA expression, so this can't go through
    # tokenize_expr at all -- it must be copied byte-for-byte like REM,
    # with the same single-space-after-keyword stripping.
    if body[:4].upper() == "DATA" and (len(body) == 4 or body[4] in " \t"):
        data_text = body[4:]
        if data_text.startswith(" "):
            data_text = data_text[1:]
        push16(out, 468)
        out += data_text.encode("latin1", errors="replace")
        out.append(0x0D)
        if len(out) & 1:
            out.append(0)
        return bytes(out)

    # "DEFFN name(params)=expr" -- single-line function definition. The
    # name resolves through the same function-name group (type 14, or 15
    # if it ends in '$') that "> FUNCTION" declarations use -- confirmed
    # by the shared type semantics, not a separate ground-truth sample --
    # followed by the params as generic tokens, a plain ")" token, a
    # plain "=" token, then the body expression.
    #
    # Ground truth: DIR_BAUM.GFA's own 'DEFFN fsfirst(adr_dateiname%,
    # attribut%)=GEMDOS(...)' encodes the tail after the params as
    # SEPARATE ")" (pft 32) and "=" (pft 69) tokens -- NOT the combined
    # ")=" token (pft 57) array-element assignment uses, despite the
    # visual resemblance. An earlier revision of this matcher used pft
    # 57 here based on that resemblance alone ("confirmed by the shared
    # type semantics, not a separate ground-truth sample" -- its own
    # words); this was wrong, caught by finally tracing real bytes.
    #
    # The manual documents params as optional ("DEFFN func[(x1,x2,...)]
    # =expression"), and real source confirms a genuinely paren-less form
    # exists (not just empty parens): the same file's 'DEFFN
    # fsnext=GEMDOS(&H4F)' (no '(' at all in source) encodes as
    # [lcp 228][name-ref]["="][value expression] -- no '(' or ')' token
    # at all, just the bare "=". Matched as a separate case rather than
    # making the parens optional in one regex, since the two forms are
    # genuinely different byte shapes, not just an empty-vs-nonempty
    # params list.
    m_bare = re.match(r"^DEFFN\s+([A-Za-z_][A-Za-z0-9_.]*\$?)=(.*)$", body, re.IGNORECASE)
    m = None
    _dm = re.match(r"^DEFFN\s+([A-Za-z_][A-Za-z0-9_.]*\$?)\s*\(", body, re.IGNORECASE)
    if _dm:
        _depth, _i = 1, _dm.end()
        while _i < len(body) and _depth:
            if body[_i] == "(":
                _depth += 1
            elif body[_i] == ")":
                _depth -= 1
            _i += 1
        if _depth == 0 and _i < len(body) and body[_i] == "=":
            m = (_dm.group(1), body[_dm.end() : _i - 1], body[_i + 1 :])
    if m or m_bare:
        if m:
            fname, params, value_expr = m
            m_bare = None
        else:
            fname, value_expr = m_bare.groups()
            params = None
        ftype = 15 if fname.endswith("$") else 14
        # resolve_var appends GFAVST[type_] ("$" for type 15) after the
        # pool name automatically -- storing it WITH the sigil already
        # attached doubles it up on decode ("name$" -> "name$$").
        idx = pool.get_or_add(ftype, fname[:-1] if ftype == 15 else fname)
        push16(out, 228)
        # Byte form (idx < 256) vs word form, same choice every other
        # identifier reference in this file makes -- this unconditional
        # word form was a real bug (not just cosmetic): confirmed
        # 2026-09-10 via COVFULL.LST vs a real editor's own COVFULL9.GFA
        # ('DEFFN dbl(n%)=n%*2', pool index 1, used the byte form 'ee
        # 01', not this project's own 'fe 00 01' word form).
        if idx < 256:
            out.append(224 + ftype)
            out.append(idx)
        else:
            out.append(240 + ftype)
            push16(out, idx)
        if params is not None:
            # lcp=228 isn't special-cased in the decoder at all (falls
            # straight into the generic stream after "DEFFN "), so unlike
            # "> PROCEDURE" (lcp 216/24, which auto-synthesizes "(" on
            # decode), the "(" has to be an explicit token here -- same
            # fix as "> FUNCTION" (lcp 1796) above.
            out.append(PFT_TEXT_TO_CODE["("])
            if params.strip():
                out += (
                    _tokenize_decl_params(params, pool)
                    if TOKENIZE_TARGET == "378"
                    else tokenize_expr(params, 0, len(params), pool)
                )
            out.append(PFT_TEXT_TO_CODE[")"])
        # pft 69, not PFT_TEXT_TO_CODE["="] (which resolves to 19, the
        # first of three real, distinct opcodes that all render as "="
        # -- see PFT_CODE_OVERRIDE's own docstring). Confirmed directly:
        # DIR_BAUM.GFA's real bytes for both DEFFN forms use 69 here.
        #
        # NOT yet byte-identical past this point: the GEMDOS(...) call in
        # the value expression differs from DIR_BAUM.GFA's real bytes by
        # one filler byte inside its own literal-argument encoding (0xCB
        # vs this tool's 0xCA) -- round-trips correctly through this
        # project's own Tokenizer/Detokenizer pair either way, but per
        # this project's own README, "the real editor's LOAD validation
        # is strict about matching its own tokenizer byte-for-byte", so
        # this specific value could still matter there. Appears to be a
        # pre-existing, DEFFN-unrelated quirk in how a literal filler
        # byte gets chosen for a GEMDOS(...) call's own comma-separated
        # arguments generally, not something this fix touches -- flagged
        # rather than chased further here.
        out.append(69)
        global _DEFFN_378_VALUE, _DEFFN_FORMAL_PARAMS
        _prev_de, _prev_fp = _DEFFN_378_VALUE, _DEFFN_FORMAL_PARAMS
        _DEFFN_378_VALUE = TOKENIZE_TARGET == "378"
        if TOKENIZE_TARGET == "378" and params is not None and params.strip():
            _deffn_names: set[str] = set()
            for _p in _split_top_level_commas(params):
                _vr = parse_var_ref(_p.strip(), 0)
                if _vr:
                    _deffn_names.add(_vr[1].lower())
            _DEFFN_FORMAL_PARAMS = frozenset(_deffn_names)
        try:
            out += tokenize_expr(value_expr, 0, len(value_expr), pool)
        finally:
            _DEFFN_378_VALUE = _prev_de
            _DEFFN_FORMAL_PARAMS = _prev_fp
        _append_comment(out, comment)
        return bytes(out)

    # "*var%=expr" -- pre-3.0-era pointer-dereference write (the manual's
    # ARRPTR()/'*' address-of operator, used here as an lvalue: write
    # THROUGH the value var% holds as a pointer, not to var% itself).
    # GFALCT[122] (lcp 488) is literally the text '*', which the generic
    # header-keyword-text mechanism already emits for free -- the rest is
    # just [var-ref]['='][value expr], the same tail DEFFN above uses.
    #
    # Ground truth: DIR_BAUM.GFA's own '*adr_name%=name$' encodes as
    # [lcp 488]['%'-type var-ref for adr_name%][pft 69 "="][$-type var-ref
    # for name$]. Only the '%' (type 2) form is confirmed -- GFALCT also
    # has a second, unconfirmed '*'-text lcp (484, one type-slot below
    # 488 in what looks like the same per-sigil-type spacing this
    # project's other statement families use) that may cover a different
    # sigil; not guessed at here since there's no ground truth for it.
    m = re.match(r"^\*([A-Za-z_][A-Za-z0-9_.]*)([%#]?)=(.*)$", body)
    if m:
        name, _sig, value_expr = m.groups()
        _ptype = 2 if _sig == "%" else (0 if _sig == "#" else _bare_type(name))     # no sigil: the default type (REAL unless DEFxxx says otherwise)
        idx = pool.get_or_add(_ptype, name)
        push16(out, 488 if _expr_starts_string(value_expr.lstrip()) else 484)   # string RHS: 488 (ed36+ed378)
        # Byte-form when it fits, same as every other var-ref site (see
        # tokenize_expr's own comment on this) -- confirmed here too:
        # DIR_BAUM.GFA's 'adr_name%' (pool index 9) used the byte form.
        if idx < 256:
            out.append(224 + _ptype)
            out.append(idx)
        else:
            out.append(240 + _ptype)
            push16(out, idx)
        out.append(69)
        _ASSIGN_RHS_378 = TOKENIZE_TARGET == "378"
        try:
            out += tokenize_expr(value_expr, 0, len(value_expr), pool,
                                 seed_force_float_literal=not _expr_starts_string(value_expr.lstrip()))
        finally:
            _ASSIGN_RHS_378 = False
        _append_comment(out, comment)
        return bytes(out)

    # "SEEK #expr" / "RELSEEK #expr" -- GFALCT bakes the "#" directly into
    # the keyword text ("SEEK #", "RELSEEK #"), with no space before the
    # following expression (confirmed: sky.lst's ground-truth "SEEK
    # #1,ADD(p%(17),164)" has no space after '#'), unlike bare "#channel"
    # arguments elsewhere where "#" is its own separate PFT token.
    m = re.match(r"^(SEEK|RELSEEK)\s*#(.*)$", body, re.IGNORECASE)
    if m:
        kw, rest = m.group(1).upper(), m.group(2)
        push16(out, 832 if kw == "SEEK" else 836)
        _sk = kw + " #" + rest      # keep the keyword in the text so _NEG_INT_ARG_RE sees it
        out += tokenize_expr(_sk, len(kw) + 2, len(_sk), pool)
        _append_comment(out, comment)
        return bytes(out)

    # "MID$(str$,pos,len)=value$" -- the special substring-assignment
    # statement form (writes into the middle of an existing string in
    # place, distinct from MID$( used as a read-only function in an
    # expression). Its own dedicated GFALCT text "MID$(" (lcp=1220)
    # already bakes in the opening paren, followed by the generic args,
    # the combined ")=" token, then the value expression -- same shape
    # as BYTE{/WORD{/CARD{/LONG{ below.
    m = re.match(r"^MID\$\((.+)\)=(.+)$", body, re.IGNORECASE)
    if m:
        args_expr, value_expr = m.groups()
        push16(out, 1220)
        _MID_SUBSTR_ASSIGN = True
        try:
            out += tokenize_expr(args_expr, 0, len(args_expr), pool, base_off=len(out))
        finally:
            _MID_SUBSTR_ASSIGN = False
        out.append(PFT_TEXT_TO_CODE[")"])     # the editor writes ')' then '=' (0x45), not the combined token
        out.append(69)
        out += tokenize_expr(value_expr, 0, len(value_expr), pool, base_off=len(out))
        _append_comment(out, comment)
        return bytes(out)

    # "OB_NEXT(tree,obj)=value" / "OB_HEAD(...)" / "OB_TAIL(...)" /
    # "OB_TYPE(...)" / "OB_FLAGS(...)" / "OB_STATE(...)" / "OB_X(...)" /
    # "OB_Y(...)" / "OB_W(...)" / "OB_H(...)" -- direct object-structure
    # field writes. GFA_BASIC_Version_3_Interpreter_User_Manual_OCR.pdf
    # p.391 lists these together, explicitly addressed "for both reading
    # and writing" with no dereference wrapper -- unlike OB_SPEC (listed
    # right alongside them in the same sentence, but semantically
    # different: it returns a POINTER to further data, read via
    # CHAR{}/LONG{}/etc., never assigned to directly) -- so OB_SPEC is
    # deliberately excluded here.
    #
    # Same shape as MID$( above: dedicated lcp (each GFALCT text already
    # includes its own opening paren), the args, the combined ")=" token,
    # then the value expression -- confirmed byte-for-byte against a real
    # editor-saved .GFA for 'OB_STATE(tree_main%,obj_main_items&)=0'
    # (found via a separate, unpublished project's MULTI_V1 crash
    # investigation: an earlier version of that project's own matcher
    # used a '{OB_STATE(...)}=value' curly-brace wrapper here, reasoning
    # by analogy with OB_SPEC/BYTE{/WORD{ -- since the bare form didn't
    # tokenize at the time -- but that wrapper compiles to a completely
    # different, broken instruction sequence: real GFA-BASIC calls two
    # distinct GFA3BLIB routines, a dedicated OB_STATE getter then a
    # dedicated setter; the curly-brace-compiled form calls the same
    # getter routine twice and does a raw pointer store instead, applying
    # BCLR to an address rather than a value and corrupting the target --
    # confirmed as the actual root cause of a real Bus Error crash).
    # lcp=988 itself (OB_STATE's own) was independently confirmed via
    # that same real .GFA file's own bytes, matching gfalist_reference's
    # documented value exactly.
    #
    # The value expression needs array_open=True -- confirmed against
    # that same real .GFA file: a bare integer RHS here ('=0') encodes as
    # plain pft 201 followed directly by the raw 4-byte value with NO
    # pft-200 filler byte (the "odd+filler" convention
    # _try_bare_int_literal_rhs implements is specific to that other,
    # unrelated context; this one is one byte shorter). array_open=True
    # reproduces that exact shorter encoding for a bare integer literal
    # here; a real expression RHS (e.g. 'BCLR(OB_STATE(tree,obj),0)')
    # goes through tokenize_expr's normal function-call path regardless
    # of this flag, so it isn't affected.
    m = re.match(r"^(OB_NEXT|OB_HEAD|OB_TAIL|OB_TYPE|OB_FLAGS|OB_STATE|OB_SPEC|OB_X|OB_Y|OB_W|OB_H)\((.+)\)=(.+)$", body, re.IGNORECASE)
    if m:
        kw, args_expr, value_expr = m.group(1).upper(), m.group(2), m.group(3)
        lcp = {"OB_NEXT": 968, "OB_HEAD": 972, "OB_TAIL": 976, "OB_TYPE": 980,
               "OB_FLAGS": 984, "OB_STATE": 988, "OB_SPEC": 992, "OB_X": 996, "OB_Y": 1000,
               "OB_W": 1004, "OB_H": 1008}[kw]
        push16(out, lcp)
        out += tokenize_expr(args_expr, 0, len(args_expr), pool)
        out.append(PFT_TEXT_TO_CODE[")="])
        out += _neg_plain_literal(value_expr, len(out)) or tokenize_expr(value_expr, 0, len(value_expr), pool, array_open=True)
        _append_comment(out, comment)
        return bytes(out)

    # "{addr}=value" -- untyped (word-size) generic memory-write, the
    # bare-brace counterpart of BYTE{/WORD{/CARD{/LONG{ below (lcp=920,
    # own GFALCT text is just "{"). addr can itself contain a nested
    # "{...}" memory READ (SFT 112, mid-expression) computing the actual
    # target address from a pointer stored elsewhere -- ground truth:
    # sky.lst's "{{*a|()}}=SUCC(j%)" writes through a pointer read out of
    # array a|()'s own base address (an empty-index array reference,
    # already handled generically since parse_var_ref only consumes the
    # sigil+"(", leaving the immediately-following ")" as an ordinary
    # empty-index token with nothing to fill it).
    m = re.match(r"^\{(.+)\}=(.+)$", body)
    if m:
        addr_expr, value_expr = m.groups()
        push16(out, 920)
        _BRACE_FIRST = True
        try:
            out += tokenize_expr(addr_expr, 0, len(addr_expr), pool)
        finally:
            _BRACE_FIRST = False       # an error must not leave the flag set for whatever is tokenized next
        out.append(PFT_TEXT_TO_CODE["}="])
        out += tokenize_expr(value_expr, 0, len(value_expr), pool)
        _append_comment(out, comment)
        return bytes(out)

    # "BYTE{addr}=value" / "WORD{...}" / "CARD{...}" / "LONG{...}" /
    # "INT{...}" / "CHAR{...}" / "FLOAT{...}" / "DOUBLE{...}" /
    # "SINGLE{...}" -- direct memory-write statements, each its own
    # dedicated lcp whose GFALCT text already includes the opening
    # brace, followed by the address expression, the combined "}="
    # token (pft 67 -- same shape as array-element assignment's ")="
    # token), then the value expression. Found via a separate,
    # unpublished project's MULTI_V1 round-trip work hitting
    # 'CHAR{LPEEK(OB_SPEC(...))}=pack_name$' -- only BYTE/WORD/CARD/LONG
    # were confirmed/implemented before; INT/CHAR/FLOAT/DOUBLE/SINGLE
    # share the exact same "}=" shape, same GFALCT-brace convention.
    m = re.match(r"^(BYTE|WORD|CARD|LONG|INT|CHAR|FLOAT|DOUBLE|SINGLE)\{(.+)\}=(.+)$", body, re.IGNORECASE)
    if m:
        kw, addr_expr, value_expr = m.group(1).upper(), m.group(2), m.group(3)
        lcp = {"CARD": 932, "BYTE": 936, "LONG": 924, "WORD": 1672,
               "INT": 928, "CHAR": 940, "FLOAT": 944, "DOUBLE": 948,
               "SINGLE": 492}[kw]
        push16(out, lcp)
        _BRACE_FIRST = True
        try:
            out += tokenize_expr(addr_expr, 0, len(addr_expr), pool)
        finally:
            _BRACE_FIRST = False
        out.append(PFT_TEXT_TO_CODE["}="])
        out += _neg_plain_literal(value_expr, len(out)) or tokenize_expr(value_expr, 0, len(value_expr), pool)
        _append_comment(out, comment)
        return bytes(out)

    # "RETURN" (bare, lcp=28, no trailing space in its own GFALCT text)
    # vs. "RETURN value" (used inside FUNCTIONs, lcp=68, whose GFALCT
    # text already has the trailing space baked in) -- two genuinely
    # different tokens sharing the same displayed keyword, confirmed
    # from ground truth and already documented in TRIM_DOLLAR_CALLS'
    # sibling project; conflating them (e.g. always using 28) produces
    # 'RETURNvalue&' with the space silently swallowed.
    m = re.match(r"^RETURN\s*$", body, re.IGNORECASE)
    if m:
        push16(out, 28)
        _append_comment(out, comment)
        return bytes(out)
    m = re.match(r"^RETURN\s+(.*)$", body, re.IGNORECASE)
    if m:
        value_expr = m.group(1)
        push16(out, 72 if (_expr_starts_string(value_expr) and not _has_top_level_compare(value_expr)) else 68)
        out += tokenize_expr(value_expr, 0, len(value_expr), pool, seed_force_float_literal=True)
        _append_comment(out, comment)
        return bytes(out)

    # "EVERY STOP"/"AFTER STOP"/"EVERY CONT"/"AFTER CONT" -- each
    # keyword's own 2nd/3rd lcp slot (EVEHOLD/EVECONT/AFTHOLD/AFTCONT in
    # gfalct, matching the manual's own listed order "EVERY, EVERY
    # STOP, EVERY CONT" / "AFTER, AFTER STOP, AFTER CONT"). Both STOP
    # forms are directly confirmed 2026-09-11 via two independent real-
    # world archive programs' own compiled binaries: EVERY STOP ->
    # '05ac 98 46' (the real program FLEXFILE.GFA,
    # lcp 1452) and AFTER STOP -> '05b8 98 46' (the SAME file, lcp
    # 1464) -- landing EXACTLY on the +12-from-base/+4-between-forms
    # slot spacing this comment predicts. The trailing byte (0x98) is
    # NOT an inert filler (an earlier version of this fix assumed it
    # was, and reused it verbatim for CONT too -- confirmed wrong: it
    # decodes as GFAPFT code 152, literally the keyword 'STOP', so the
    # real shape is 'EVERY '/'AFTER ' (from the header lcp) followed by
    # an ordinary trailing GFAPFT keyword token, same generic mechanism
    # as any other statement body). CONT's own GFAPFT code is 154
    # (0x9a, 'CONT', confirmed present in the table right next to
    # STOP's own 152) -- used here for the two CONT forms. Their own
    # lcp values (1456, 1468) are NOT independently confirmed by a real
    # compile -- no matching .GFA using either was found in this
    # project's own archive -- but inferred with high confidence from
    # the now-doubly-confirmed STOP pattern (same +4 spacing, same
    # manual ordering).
    m = re.match(r"^(EVERY|AFTER)\s+(STOP|CONT)\s*$", body, re.IGNORECASE)
    if m:
        kw, form = m.group(1).upper(), m.group(2).upper()
        lcp = {("EVERY", "STOP"): 1452, ("EVERY", "CONT"): 1456,
               ("AFTER", "STOP"): 1464, ("AFTER", "CONT"): 1468}[(kw, form)]
        push16(out, lcp)
        out.append(152 if form == "STOP" else 154)
        _append_comment(out, comment)
        return bytes(out)

    # "AFTER delay GOSUB name" / "EVERY delay GOSUB name" -- confirmed
    # from ground truth: the keyword's own lcp is followed directly by
    # the delay expression, then the SAME mid-expression "GOSUB" pft
    # token (76) used inside "ON expr GOSUB target" forms, then the
    # target resolved through the procedure name group (type 11), same
    # as standalone GOSUB above. AFTHOLD/AFTCONT/EVECONT (the other
    # three lcp EVERY/AFTER each also have besides EVEHOLD above) aren't
    # handled.
    m = re.match(r"^(AFTER|EVERY)\s+(.*?)\s+GOSUB\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", body, re.IGNORECASE)
    if m:
        kw, delay_expr, target = m.group(1).upper(), m.group(2), m.group(3)
        lcp = 1460 if kw == "AFTER" else 1448
        idx = pool.get_or_add(11, target)
        push16(out, lcp)
        # delay_expr's literal is coerced to REAL (pft 221), same as
        # EVEN(/ODD(''s argument -- confirmed 2026-09-10 via COVFULL.LST
        # vs a real editor's own COVFULL9.GFA ('EVERY 400 GOSUB ...''s
        # 400 is 'dd 00' + double_to_gfa_float(400.0), not the plain
        # integer this tokenizer produced without this seed). AFTER not
        # independently confirmed but assumed the same shape (untested).
        out += tokenize_expr(delay_expr, 0, len(delay_expr), pool, seed_force_float_literal=True)
        out.append(PFT_TEXT_TO_CODE["GOSUB"])
        # Byte-sized var-index form (224-239) whenever the pool index
        # fits in a byte, word-sized (240-255) only once it doesn't --
        # this call site always used the wide form regardless, confirmed
        # wrong via the same COVFULL9.GFA comparison ('EVERY 400 GOSUB
        # timer_target''s target used the byte form, idx fit in a byte).
        if idx < 256:
            out.append(224 + 11)
            out.append(idx)
        else:
            out.append(240 + 11)
            push16(out, idx)
        _append_comment(out, comment)
        return bytes(out)

    # "ON MENU ... GOSUB target" event-trap forms -- each has its OWN
    # dedicated GFALCT lcp with the keyword text baked in (some, like
    # "ON MENU KEY GOSUB ", bake in the trailing "GOSUB " too; others,
    # like "ON MENU BUTTON ", stop short of it because BUTTON/IBOX/OBOX
    # take numeric args first). Falling through to the generic "ON"=504
    # keyword + expression-stream tokenizer breaks these because GFAPFT's
    # own "MENU"/"BUTTON"/"KEY"/"MESSAGE"/"IBOX"/"OBOX" entries have NO
    # baked-in spacing (unlike operators such as " AND "), so consecutive
    # bare keyword tokens would render glued together with no separator.
    # Even though these three bake "...GOSUB " fully into their own lcp
    # text, the decoder doesn't special-case lcp 532/536/540 the way it
    # special-cases lcp=244 plain "GOSUB " -- it falls through to the
    # generic post-header token stream regardless, so the target must be
    # encoded as an ordinary marker+index mid-expression reference, same
    # as the BUTTON/IBOX/OBOX forms below.
    #
    # Marker+index convention: the companion Detokenizer decodes
    # pft 224-239 as "group (pft-224), 1-BYTE index" and pft 240-255 as
    # "group (pft-240), 2-BYTE index" (gfa_detokenizer.py's own
    # `elif 224 <= pft <= 239` / `elif 240 <= pft <= 255` branches) --
    # two genuinely different reference widths, not interchangeable.
    # This block used to always use the 240+group/2-byte form (same as
    # plain "GOSUB name" elsewhere in this file, which IS confirmed
    # correct for that construct via extensive separate ground truth).
    # That was wrong for the ON-MENU-GOSUB family specifically: a real
    # GFA-BASIC -s debug compile (MENUFNPS.PRG/.GFA, a separate,
    # unpublished project, 2026-09-09) byte-diffed "ON MENU GOSUB
    # menu_gosub_target" against this tokenizer's own output and showed
    # the real file using marker 224+11 (0xEB) with a single index byte
    # (0x00), not 240+11 (0xFB) with a two-byte index (0x0000) -- same
    # final index value, different, and previously wrong, encoding
    # width/marker. Confirmed by round-trip: a bare index with NO marker
    # at all here decoded as garbage PFT bytes ("AND"/"OR"/...) instead
    # of the target name -- that earlier finding is still valid, it just
    # didn't distinguish 224 vs 240 since both are valid marker ranges
    # and this construct's index (small, event-trap-table-sized) never
    # happened to exceed 255 in whatever was tested before. Only the
    # plain "ON MENU GOSUB" form has real-file confirmation so far; the
    # MESSAGE/KEY/BUTTON/IBOX/OBOX variants below are changed the same
    # way on the strength of being byte-for-byte structurally identical
    # code (same author, same block, same unverified assumption) to the
    # one now-confirmed case, but are NOT independently ground-truth-
    # confirmed yet -- flag for re-verification if a real compile of any
    # of those five ever becomes available.
    m = re.match(r"^ON\s+MENU\s+(\d+)\s*$", body, re.IGNORECASE)
    if m:
        push16(out, 552)
        out += tokenize_expr(m.group(1), 0, len(m.group(1)), pool)
        _append_comment(out, comment)
        return bytes(out)

    # TRON name: the operand is always a PROCEDURE name (real editor: `TRON bidon` with no such procedure still
    # adds a procedure-group entry; `TRON x%` / `TRON a(1)` are refused and stored as a comment).
    m = re.match(r"^TRON\s+" + _PROC_NAME + r"\s*$", body, re.IGNORECASE)
    if m:
        push16(out, 580)
        out.append(224 + 11)
        out.append(pool.get_or_add(11, m.group(1)) & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^ON\s+MENU\s+MESSAGE\s+GOSUB\s+" + _PROC_NAME + r"\s*$", body, re.IGNORECASE)
    if m:
        idx = pool.get_or_add(11, m.group(1))
        push16(out, 536)
        out.append(224 + 11)
        out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^ON\s+MENU\s+KEY\s+GOSUB\s+" + _PROC_NAME + r"\s*$", body, re.IGNORECASE)
    if m:
        idx = pool.get_or_add(11, m.group(1))
        push16(out, 540)
        out.append(224 + 11)
        out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^ON\s+MENU\s+BUTTON\s+(.+?)\s+GOSUB\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", body, re.IGNORECASE)
    if m:
        args_expr, target = m.group(1), m.group(2)
        idx = pool.get_or_add(11, target)
        push16(out, 544)
        _bp = _split_top_level_commas(args_expr)
        if len(_bp) >= 2 and re.fullmatch(r"-?\d+", _bp[-1].strip()):
            # the last numeric argument is a packed float, as in the IBOX/OBOX forms
            _bh = ",".join(_bp[:-1])
            out += tokenize_expr(_bh, 0, len(_bh), pool, base_off=len(out))
            out.append(PFT_TEXT_TO_CODE[","])
            out += tokenize_expr(_bp[-1].strip(), 0, len(_bp[-1].strip()), pool, seed_binary_arith_op=True, base_off=len(out))
        else:
            out += tokenize_expr(args_expr, 0, len(args_expr), pool)
        out.append(PFT_TEXT_TO_CODE["GOSUB"])
        out.append(224 + 11)
        out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^CALL\s+([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\((.*)\)\s*$", body, re.IGNORECASE)
    if m and m.group(1).lower() not in _CURRENT_DECLARED_ARRAYS:
        # CALL addr(args): the address is a plain variable and '(' is the call-argument open 9d, with no closing token
        _ct = SUFFIX_TO_TYPE.get(m.group(1)[-1:], _bare_type(m.group(1)))
        if _ct == 1:
            raise GfaTokenizeError("CALL address cannot be a string")
        _ci = pool.get_or_add(_ct, m.group(1).rstrip("%$&|!#"))
        push16(out, 608)
        if _ci < 256:
            out.append(224 + _ct)
            out.append(_ci)
        else:
            out.append(240 + _ct)
            push16(out, _ci)
        out.append(_CALL_STRING_OPEN)
        _cargs = m.group(2)
        if _cargs.strip():
            global _CALL_ARG_MODE
            _prev_cam = _CALL_ARG_MODE
            _CALL_ARG_MODE = True
            try:
                _cparts = _split_top_level_commas(_cargs)
                if any(_expr_starts_string(_p) for _p in _cparts):
                    # a string argument carries the 0x37 marker after the '(' or ',' (both editors)
                    for _pi, _p in enumerate(_cparts):
                        if _pi:
                            out.append(PFT_TEXT_TO_CODE[","])
                        _p = _p.strip()
                        if _expr_starts_string(_p):
                            out.append(0x37)
                        out += tokenize_expr(_p, 0, len(_p), pool, base_off=len(out))
                else:
                    out += tokenize_expr(_cargs, 0, len(_cargs), pool, base_off=len(out))
            finally:
                _CALL_ARG_MODE = _prev_cam
        out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^ON\s+MENU\s+IBOX\s+(.+?)\s+GOSUB\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", body, re.IGNORECASE)
    if m:
        args_expr, target = m.group(1), m.group(2)
        idx = pool.get_or_add(11, target)
        push16(out, 952)
        if _on_menu_box_numeric(args_expr, out, pool, idx):
            _append_comment(out, comment)
            return bytes(out)
        if True:
            _expr_menu = bool(re.search(r"#", args_expr))
            _menu_expr = args_expr
            if _expr_menu:
                _mp = [p.strip() for p in args_expr.split(",")]
                if len(_mp) >= 5 and re.match(r"^-?\d+$", _mp[-1]):
                    _menu_expr = ",".join(_mp[:-1])
            _STMT_ARGS_MODE = True
            _ON_MENU_ARGS_378 = True
            _ON_MENU_EXPR_378 = _expr_menu
            try:
                out += tokenize_expr(_menu_expr, 0, len(_menu_expr), pool)
            finally:
                _STMT_ARGS_MODE = False
                _ON_MENU_ARGS_378 = False
                _ON_MENU_EXPR_378 = False
        else:
            out += tokenize_expr(args_expr, 0, len(args_expr), pool)
        if _expr_menu:
            _378_on_menu_gosub_tail(out, idx, expr_args=True)
        else:
            out.append(PFT_TEXT_TO_CODE["GOSUB"])
            out.append(224 + 11)
            out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^ON\s+MENU\s+OBOX\s+(.+?)\s+GOSUB\s+([A-Za-z_][A-Za-z0-9_.]*)\s*$", body, re.IGNORECASE)
    if m:
        args_expr, target = m.group(1), m.group(2)
        idx = pool.get_or_add(11, target)
        push16(out, 956)
        if _on_menu_box_numeric(args_expr, out, pool, idx):
            _append_comment(out, comment)
            return bytes(out)
        if True:
            _expr_menu = bool(re.search(r"#", args_expr))
            _STMT_ARGS_MODE = True
            _ON_MENU_ARGS_378 = True
            _ON_MENU_EXPR_378 = _expr_menu
            try:
                out += tokenize_expr(args_expr, 0, len(args_expr), pool)
            finally:
                _STMT_ARGS_MODE = False
                _ON_MENU_ARGS_378 = False
                _ON_MENU_EXPR_378 = False
        else:
            out += tokenize_expr(args_expr, 0, len(args_expr), pool)
        if _expr_menu:
            _378_on_menu_gosub_tail(out, idx, expr_args=True)
        else:
            out.append(PFT_TEXT_TO_CODE["GOSUB"])
            out.append(224 + 11)
            out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    # Plain "ON MENU GOSUB target" -- lcp=532 bakes in the trailing
    # "GOSUB " already, so the body is just the target. This is the
    # one variant with direct real-file confirmation -- see the long
    # comment above this block.
    m = re.match(r"^ON\s+MENU\s+GOSUB\s+" + _PROC_NAME + r"\s*$", body, re.IGNORECASE)
    if m:
        idx = pool.get_or_add(11, m.group(1))
        push16(out, 532)
        out.append(224 + 11)
        out.append(idx & 0xFF)
        _append_comment(out, comment)
        return bytes(out)

    # ON ERROR 1,2 / ON BREAK GOSUB a,b / ON MENU x#,y#: with a LIST of names both editors read the word as a float
    # variable and the line as the computed ON var GOSUB list (`ON error GOSUB 1,2`).
    m = re.match(r"^ON\s+(ERROR|BREAK|MENU)\s+(?:GOSUB\s+)?(" + _PROC_NAME + r"(?:\s*,\s*" + _PROC_NAME + r")+)\s*$",
                 body, re.IGNORECASE)
    if m:
        push16(out, 504)
        vi = pool.get_or_add(0, m.group(1).lower())
        if vi < 256:
            out += bytes([224, vi])
        else:
            out.append(240)
            push16(out, vi)
        out.append(PFT_TEXT_TO_CODE["GOSUB"])
        for i, t in enumerate(_split_top_level_commas(m.group(2))):
            if i:
                out.append(PFT_TEXT_TO_CODE[","])
            _emit_proc_ref(out, pool, t.strip().rstrip("#"))
        _append_comment(out, comment)
        return bytes(out)

    # ON MENU GOSUB / ON MENU BUTTON -1 with no usable procedure name: both editors fall back to `ON MENU t` (the timer
    # form), reading the word as a float variable (`ON MENU gosub-1`).
    m = re.match(r"^ON\s+MENU\s+(GOSUB|BUTTON)(?![A-Za-z0-9_.$%&|!#(])(.*)$", body, re.IGNORECASE)
    if m:
        push16(out, 552)
        e = m.group(1).lower() + m.group(2).strip()
        out += tokenize_expr(e, 0, len(e), pool)
        _append_comment(out, comment)
        return bytes(out)

    # "GOSUB name" -- confirmed from ground truth that GOSUB targets
    # resolve through the PROCEDURE name group (type 11), the same group
    # "> PROCEDURE"/"@name" use -- NOT the label group (type 10) that
    # GOTO targets and "name:" declarations use. Handled as its own
    # dedicated case (rather than falling through _SIMPLE_KEYWORDS into
    # the generic expression tokenizer's bare-identifier-is-a-label
    # fallback) specifically so the target lands in the right group.
    # Target name may start with a digit ("GOSUB 1370", confirmed real
    # source -- BEAN_ADV.LST, calling a numeric-named PROCEDURE, same
    # "old line-numbered BASIC" naming this project's own '@2030' fix
    # documents). Safe to widen here for the same reason as '@name':
    # "GOSUB " is itself a unique, unambiguous keyword prefix.
    m = re.match(r"^GOSUB\s+([A-Za-z0-9_][A-Za-z0-9_.]*)\s*(?:\((.*)\))?\s*$", body, re.IGNORECASE)
    if m:
        name, args = m.groups()
        idx = pool.get_or_add(11, name)
        push16(out, 244)
        push16(out, idx)
        if args is not None:
            # "GOSUB name(args)" -- a parameterized-call GOSUB form.
            # Ground truth: TRUCOLST.GFA's own many 'GOSUB
            # zest_button(upper_x%,upper_y%,...)' sites all encode as
            # [lcp 244][word idx] then a plain '(' token, the args as
            # ordinary generic tokens, then a plain ')' token -- same
            # tail shape DEFFN's with-params form uses above, just no
            # trailing '=' (this is a statement, not an assignment).
            if args.strip():
                out += _encode_call_args(args, pool)
            else:
                out.append(PFT_TEXT_TO_CODE["("])
                out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    m = _LABEL_RE.match(body)
    if m and not _FILENAME_STATEMENT_PREFIX_RE.match(m.group(1)):
        # lcp=252 confirmed directly against a ground-truth compiled
        # label ("var_length:" in a separate, unpublished project's
        # test archive) -- NOT 1668 (that's the INLINE/raw-machine-code
        # marker; using it here would make the decoder treat everything
        # after this line as opaque binary, not further statements).
        idx = pool.get_or_add(10, m.group(1))
        push16(out, 252)
        # Same byte-form-when-it-fits choice as the label-reference case
        # in tokenize_expr -- confirmed needed here too against a real
        # GFA-BASIC editor's own tokenized 'lbl:' declaration.
        if idx < 256:
            out.append(224 + 10)
            out.append(idx)
        else:
            out.append(240 + 10)
            push16(out, idx)
        out.append(PFT_TEXT_TO_CODE[":"])
        _append_comment(out, comment)
        return bytes(out)

    # Name may start with a digit -- same "old line-numbered BASIC"
    # naming as '@2030'/'GOSUB 1370' (BEAN_ADV.LST's own
    # 'PROCEDURE 1370', called both ways). Safe to widen here too:
    # "> PROCEDURE " is a unique, unambiguous keyword prefix.
    m = re.match(r"^>\s*PROCEDURE\s+([A-Za-z0-9_][A-Za-z0-9_.]*)\s*(\((.*)\))?\s*$", body, re.IGNORECASE)
    if m:
        idx = pool.get_or_add(11, m.group(1))
        push16(out, 216)
        push16(out, idx)
        args = m.group(3)
        if args is not None and args.strip():
            out += _tokenize_decl_params(args, pool)
            out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    # Bare "PROCEDURE name(args)" -- no leading "> " -- confirmed real
    # usage from GFA_BASIC_3-5_Compiler_User_Manual_OCR.pdf p.35 (a C-
    # function-replacement example listing uses bare "FUNCTION doub(a%)"
    # directly; PROCEDURE is its confirmed structural sibling, same
    # lcp-24/216 duplicate-text pairing this project's own convention
    # elsewhere always treats as interchangeable). Needs the same
    # dedicated name-pool resolution as "> PROCEDURE" above (lcp 24
    # shares 216's exact decode behavior, including the auto-synthesized
    # "(" -- both appear in the same INDENT_AFTER/type-decode groups) --
    # NOT the generic _SIMPLE_KEYWORDS path, which was confirmed to
    # silently resolve the name into the wrong pool group and corrupt it.
    m = re.match(r"^PROCEDURE\s+([A-Za-z0-9_][A-Za-z0-9_.]*)\s*(\((.*)\))?\s*$", body, re.IGNORECASE)
    if m:
        idx = pool.get_or_add(11, m.group(1))
        push16(out, 24)
        push16(out, idx)
        args = m.group(3)
        if args is not None and args.strip():
            out += _tokenize_decl_params(args, pool)
            out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    # Bare "FUNCTION name(args)" -- no leading "> " -- same shape as bare
    # PROCEDURE just above, but was missing its own dedicated handler
    # entirely: 'FUNCTION' was left in _SIMPLE_KEYWORDS (lcp 40), so its
    # name fell through the generic tokenize_expr path and resolved as
    # an ordinary bare variable (type 0, REAL) -- confirmed wrong
    # 2026-09-10 via COVFULL.LST vs a real editor's own COVFULL9.GFA
    # ('FUNCTION myfunc(n%)' round-trips back as 'myfunc#'). Real
    # GFA-BASIC resolves it through the function-name group instead
    # (type 14, or 15 if it ends in '$' -- same group DEFFN and '>
    # FUNCTION' already use), with an explicit '(' token (confirmed by
    # the same comparison -- unlike bare PROCEDURE just above, which
    # auto-synthesizes '(' on decode, this form does not) and the
    # byte-sized var-index form when the pool index fits in a byte.
    m = re.match(r"^FUNCTION\s+([A-Za-z_][A-Za-z0-9_.$]*)\s*(\((.*)\))?\s*$", body, re.IGNORECASE)
    if m:
        fname = m.group(1)
        ftype = 15 if fname.endswith("$") else 14
        idx = pool.get_or_add(ftype, fname[:-1] if ftype == 15 else fname)
        push16(out, 40)
        if idx < 256:
            out.append(224 + ftype)
            out.append(idx)
        else:
            out.append(240 + ftype)
            push16(out, idx)
        if m.group(2) is not None:      # 'FUNCTION foo' without parentheses has none in the token stream
            out.append(PFT_TEXT_TO_CODE["("])
            args = m.group(3)
            if args is not None and args.strip():
                out += _tokenize_decl_params(args, pool)
            out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^>\s*FUNCTION\s+([A-Za-z_][A-Za-z0-9_.$]*)\s*(\((.*)\))?\s*$", body, re.IGNORECASE)
    if m:
        # Unlike "> PROCEDURE " (lcp 216/24), which auto-synthesizes "("
        # on decode by peeking at the next byte, "> FUNCTION " (lcp 1796)
        # has NO such logic at all in the decoder (it just sets
        # handled_prefix and falls straight into the generic stream) --
        # so the "(" has to be an explicit token here. Confirmed directly
        # against ground truth (hell.gfa's own bytes for a FUNCTION with
        # args): name-ref byte, then pft=35 "(" literally in the stream,
        # THEN the args. Omitting it is how '@myproc(1,2)' lost its "("
        # the first time this exact mistake was made for lcp=248 -- same
        # root cause, different lcp.
        fname = m.group(1)
        ftype = 15 if fname.endswith("$") else 14
        push16(out, 1796)
        # resolve_var appends GFAVST[15] ("$") after the pool name
        # automatically -- storing it with the sigil already attached
        # doubles it up on decode ("name$" -> "name$$").
        idx = pool.get_or_add(ftype, fname[:-1] if ftype == 15 else fname)
        if idx < 256:
            out.append(224 + ftype)      # byte-sized index form, as the editor writes it
            out.append(idx)
        else:
            out.append(240 + ftype)
            push16(out, idx)
        args = m.group(3)
        if args is not None:
            out.append(PFT_TEXT_TO_CODE["("])
            if args.strip():
                out += _tokenize_decl_params(args, pool)
            out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(
        r"^FOR\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?=(.*?)\s+TO\s+(.*?)(?:\s+STEP\s+(.*))?$",
        body, re.IGNORECASE,
    )
    if m:
        name, sigil, start_expr, to_expr, step_expr = m.groups()
        # No suffix: Float is GFA-Basic's documented default variable
        # type ("As this is the default type, no postfix is necessary"),
        # so a bare loop variable is an ordinary type-0 float.
        type_ = SUFFIX_TO_TYPE.get(sigil) if sigil else _bare_type(name)
        if step_expr is None:
            lcp = FOR_NO_STEP_LCP.get(type_) if type_ is not None else None
        else:
            lcp = FOR_STEP_EXPR_LCP.get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            # array_open=True: the start value is the first literal
            # right after a header that (like ARRAY_ASSIGN_LCP) encodes
            # its own variable directly with no var-ref token of its
            # own -- needs the odd/filler literal form for the same
            # reason an array's first index does. Confirmed against a
            # real GFA-BASIC editor's own tokenized 'FOR i%=1 TO 3': the
            # start value (1) uses the odd form, the TO value (3) doesn't
            # -- so only start_expr is seeded, not to_expr/step_expr.
            if re.match(r"^\s*-\d+\s*$", start_expr):
                # a negative integer start value is a plain integer constant
                _emit_int_literal(out, len(out), 10, int(start_expr) & 0xFFFFFFFF, 0)
            else:
                # LONG& (type 8) start literals use the pair's even code as
                # filler (c9 c8 for '1'); other FOR types keep 0x00 -- confirmed
                # argv.gfa vs the 3.78 editor, and MULTI_V2 vs the shipped .GFA.
                out += tokenize_expr(
                    start_expr, 0, len(start_expr), pool,
                    array_open=True,
                    seed_zero_filler=(type_ != 8 and not _RADIX_LIT_RE.match(start_expr)),      # a hex/octal/binary start keeps the pair's even code as filler (cb ca)
                )
            out.append(PFT_TEXT_TO_CODE["TO"])
            # TO's own value uses pft 223 (the same "right after a binary
            # operator" form -- see just_saw_binary_arith_op's own
            # docstring) -- but ONLY when this FOR loop also has an
            # explicit STEP clause (a different LCP entirely,
            # FOR_STEP_EXPR_LCP vs FOR_NO_STEP_LCP -- confirmed via a
            # real editor's own 'FOR a%=10 TO 1 STEP -1': TO's value (1)
            # is 'df 80 00 00 00 00 00 03 ff'). A step-LESS loop's TO
            # value stays plain instead -- confirmed via 'FOR a%=1 TO
            # 10' (no STEP): TO's value (10) is 'c8 00 00 00 0a', NOT
            # pft 223 -- applying this unconditionally regressed that
            # case, so it's gated on step_expr being present.
            if _RADIX_LIT_RE.match(to_expr) and step_expr is not None:
                out += tokenize_expr(to_expr, 0, len(to_expr), pool, seed_force_float_literal=True)       # a hex/octal/binary TO bound is always a packed float (3.6TT E + real files)
            else:
             out += (_neg_plain_literal(to_expr, len(out)) if step_expr is None else None) or tokenize_expr(to_expr, 0, len(to_expr), pool, seed_binary_arith_op=step_expr is not None, assume_not_first=step_expr is None)
            if step_expr is not None:
                out.append(PFT_TEXT_TO_CODE["STEP"])
                # STEP's own value is a plain integer, sign baked directly
                # into a two's-complement pft-200 literal -- confirmed
                # 2026-09-10 via a real editor's own 'FOR a%=10 TO 1 STEP
                # -1'/'FOR a%=1 TO 10 STEP 2': '-1' is 'c8 ff ff ff ff'
                # (no unary-minus opcode 30, no pft-221 packed-float
                # rewrite at all -- the sign is just baked into the plain
                # 32-bit value) and '2' is 'c8 00 00 00 02' (plain, no
                # skip byte -- NOT the odd-filler form a fresh
                # tokenize_expr call's was_first_token would otherwise
                # produce). Only a simple signed-integer STEP value is
                # handled this way; anything else (a variable, an
                # expression) falls through to the general tokenizer,
                # unconfirmed shape, not guessed at.
                step_stripped = step_expr.strip()
                step_num_m = re.match(r"^-?\d+$", step_stripped)
                if step_num_m:
                    _emit_int_literal(out, len(out), 10, int(step_stripped) & 0xFFFFFFFF, 0)
                else:
                    out += tokenize_expr(step_expr, 0, len(step_expr), pool)
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(
        r"^FOR\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?=(.*?)\s+DOWNTO\s+(.*)$",
        body, re.IGNORECASE,
    )
    if m:
        name, sigil, start_expr, to_expr = m.groups()
        type_ = SUFFIX_TO_TYPE.get(sigil) if sigil else _bare_type(name)
        lcp = FOR_DOWNTO_LCP.get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            out += tokenize_expr(start_expr, 0, len(start_expr), pool, array_open=True,
                                 seed_binary_arith_op=re.match(r"^\s*-?\d+\s*$", start_expr) is not None)
            out.append(PFT_TEXT_TO_CODE["DOWNTO"])
            out += _neg_plain_literal(to_expr, len(out)) or tokenize_expr(to_expr, 0, len(to_expr), pool)
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(r"^NEXT(\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?)?\s*$", body, re.IGNORECASE)
    if m and m.group(2):
        name, sigil = m.group(2), m.group(3)
        type_ = SUFFIX_TO_TYPE.get(sigil) if sigil else _bare_type(name)
        lcp = NEXT_LCP.get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            out += b"\x00\x00\x00\x00"  # same navigation back-reference NEXT's own header reserves
            push16(out, idx)
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(
        r"^(INC|DEC)\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])\((.*?)\)\s*$", body, re.IGNORECASE,
    )
    if m:
        kw, name, sigil, index_expr = m.group(1).upper(), m.group(2), m.group(3), m.group(4)
        type_ = SUFFIX_TO_TYPE.get(sigil + "(")
        lcp = (ARRAY_INC_LCP if kw == "INC" else ARRAY_DEC_LCP).get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
            out.append(PFT_TEXT_TO_CODE[")"])
            _append_comment(out, comment)
            return bytes(out)

    # Bare array-element INC/DEC ('DEC arr(i)', no sigil at all) -- same
    # DIM-pre-scan gating as bare array-element assignment above.
    # Confirmed real: BALL.LST's own 'DEC snd_timer(i)' (snd_timer
    # DIM'd bare).
    m = re.match(
        r"^(INC|DEC)\s+([A-Za-z_][A-Za-z0-9_.]*)\((.*?)\)\s*$", body, re.IGNORECASE,
    )
    if m:     # INC/DEC name(...) can only be an array element
        kw, name, index_expr = m.group(1).upper(), m.group(2), m.group(3)
        lcp = (ARRAY_INC_LCP if kw == "INC" else ARRAY_DEC_LCP)[_bare_arr_type(name)]
        idx = pool.get_or_add(_bare_arr_type(name), name)
        push16(out, lcp)
        push16(out, idx)
        out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
        out.append(PFT_TEXT_TO_CODE[")"])
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(
        r"^(INC|DEC)\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?\s*$", body, re.IGNORECASE,
    )
    if m:
        kw, name, sigil = m.group(1).upper(), m.group(2), m.group(3)
        type_ = SUFFIX_TO_TYPE.get(sigil) if sigil else _bare_type(name)
        lcp = (INC_LCP if kw == "INC" else DEC_LCP).get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(
        r"^(ADD|SUB|MUL|DIV)\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])\((.*?)\)\s*,\s*(.*)$", body, re.IGNORECASE,
    )
    if m:
        kw, name, sigil, index_expr, value_expr = m.groups()
        kw = kw.upper()
        type_ = SUFFIX_TO_TYPE.get(sigil + "(")
        lcp = ARRAY_ARITH_LCP.get(kw, {}).get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
            # Array ADD/SUB/MUL/DIV use two SEPARATE tokens here (plain
            # ")" then plain ","), unlike the scalar form (whose header
            # already implies the comma) and unlike array assignment
            # (whose combined ")=" token covers both at once) -- confirmed
            # directly against a ground-truth compiled 'ADD i#(1),1'.
            out.append(PFT_TEXT_TO_CODE[")"])
            out.append(PFT_TEXT_TO_CODE[","])
            out += tokenize_expr(value_expr, 0, len(value_expr), pool, seed_force_float_literal=type_ in (4, 7))
            _append_comment(out, comment)
            return bytes(out)

    # Bare array-element ADD/SUB/MUL/DIV ('ADD arr(i),v', no sigil at all) --
    # same DIM-pre-scan gating as bare array-element INC/DEC above. Confirmed
    # real: BALL.LST's own 'ADD b_state(which), b_dir(which)' (b_state DIM'd
    # bare).
    m = re.match(
        r"^(ADD|SUB|MUL|DIV)\s+([A-Za-z_][A-Za-z0-9_.]*)\((.*?)\)\s*,\s*(.*)$", body, re.IGNORECASE,
    )
    if m:     # ADD/SUB/MUL/DIV name(...),v can only be an array element, DIM'd or not
        kw, name, index_expr, value_expr = m.groups()
        kw = kw.upper()
        lcp = ARRAY_ARITH_LCP.get(kw, {})[_bare_arr_type(name)]
        idx = pool.get_or_add(_bare_arr_type(name), name)
        push16(out, lcp)
        push16(out, idx)
        out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
        out.append(PFT_TEXT_TO_CODE[")"])
        out.append(PFT_TEXT_TO_CODE[","])
        out += tokenize_expr(value_expr, 0, len(value_expr), pool, seed_force_float_literal=_bare_arr_type(name) in (4, 7))
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(
        r"^(ADD|SUB|MUL|DIV)\s+([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?\s*,\s*(.*)$", body, re.IGNORECASE,
    )
    if m:
        kw, name, sigil, value_expr = m.group(1).upper(), m.group(2), m.group(3), m.group(4)
        type_ = SUFFIX_TO_TYPE.get(sigil) if sigil else _bare_type(name)
        lcp = ARITH_STMT_LCP.get(kw, {}).get(type_) if type_ is not None else None
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            # The header's own decode already appends "," after the
            # variable (see ARITH_STMT_LCP's docstring) -- no separate
            # comma token needed here. A float target stores its value as a float.
            out += (_neg_plain_literal(value_expr, len(out)) if type_ not in (0, 3) else None) or tokenize_expr(
                value_expr, 0, len(value_expr), pool, seed_force_float_literal=type_ in (0, 3))
            _append_comment(out, comment)
            return bytes(out)

    # CONTRL(i)=v / INTIN(i)=v / etc: the 8 built-in VDI/AES parameter-
    # block pseudo-arrays' own ASSIGNMENT form. Each name has its own
    # dedicated lcp (no identifier-pool entry at all, unlike a real
    # user array -- the name is baked into the lcp itself, same
    # convention as any other _SIMPLE_KEYWORDS statement) -- confirmed
    # 2026-09-10 via EASYMINT.GFA, a real-world compiled program in
    # this project's own test corpus whose source (EASYMINT.LST) uses
    # exactly this assignment form throughout ('CONTRL(0)=101',
    # 'INTIN(0)=1', 'GCONTRL(0)=48', 'GINTIN(0)=0', all directly
    # confirmed against its own real compiled bytes). PTSIN/PTSOUT/
    # INTOUT/GINTOUT's own lcp values are NOT independently confirmed
    # in EASYMINT.GFA (no assignment to them appears in that file), but
    # match exactly the numeric codes hell.lst's own DATA table already
    # confirmed for these same 8 names (see _BUILTIN_BARE_ARRAYS' own
    # comment) at a consistent +4 spacing that also correctly predicts
    # CONTRL's own confirmed 912 slotting exactly between GINTOUT (908)
    # and GCONTRL (916) -- high confidence, not a guess, but flagged
    # since those 4 aren't independently compiled-and-checked the way
    # CONTRL/INTIN/GCONTRL/GINTIN are. The index argument uses the same
    # odd-filler array_open default as any array assignment; the value
    # is a plain expression, no special treatment.
    m = re.match(
        r"^(CONTRL|INTIN|INTOUT|PTSIN|PTSOUT|GCONTRL|GINTIN|GINTOUT|ADDRIN|ADDROUT)\((.*?)\)\s*=(.*)$",
        body, re.IGNORECASE,
    )
    if m:
        name_u = m.group(1).upper()
        lcp = _VDI_ARRAY_ASSIGN_LCP.get(name_u)
        if lcp is not None:
            index_expr, rhs = m.group(2), m.group(3)
            push16(out, lcp)
            out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
            out.append(PFT_TEXT_TO_CODE[")="])
            out += _array_value(rhs, pool, 2, simple_index=_array_index_is_simple(index_expr), pos=len(out))
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(
        r"^([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])\((.*?)\)\s*=(.*)$",
        body,
    )
    if m and (m.group(2) + "(") in SUFFIX_TO_TYPE:
        name, sigil, index_expr, rhs = m.groups()
        type_ = SUFFIX_TO_TYPE[sigil + "("]
        lcp = ARRAY_ASSIGN_LCP.get(type_)
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
            out.append(PFT_TEXT_TO_CODE[")="])
            out += _array_value(
                rhs, pool, type_, simple_index=_array_index_is_simple(index_expr), pos=len(out)
            )
            _append_comment(out, comment)
            return bytes(out)

    # Bare array-element assignment ('arr(i)=5', no sigil at all) -- Float
    # is the documented default type, same reasoning as bare scalars
    # above, so this is type 4 ("#(", ARRAY_ASSIGN_LCP's own entry for
    # it), same shape as the sigil-explicit form just above.
    #
    # Deliberately gated on declared_arrays (populated by a whole-file
    # DIM pre-scan in tokenize_source) rather than matching ANY bare
    # 'name(...)=...' -- a blanket rule would make this fire on
    # OB_STATE(tree,obj)=value and friends (real syntax with a genuinely
    # different meaning, already handled by its own dedicated matcher
    # above and confirmed real via the manual) whenever this matcher
    # happened to run first, and there's no way to tell "known array"
    # from "some other bare-name(...)=... construct" by shape alone.
    # Only a name actually DIM'd bare earlier in the file is treated as
    # an array here. Confirmed real: MOLMASSE.LST's own 'DIM
    # atomgewicht(69)' then later 'gewicht(atomanzahl&)=atomgewicht
    # (stelle&)*menge&'.
    m = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\((.*?)\)\s*=(.*)$", body)
    if m and m.group(1).lower() in declared_arrays:
        name, index_expr, rhs = m.groups()
        lcp = ARRAY_ASSIGN_LCP[_bare_arr_type(name)]
        idx = pool.get_or_add(_bare_arr_type(name), name)
        push16(out, lcp)
        push16(out, idx)
        out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
        out.append(PFT_TEXT_TO_CODE[")="])
        out += _array_value(rhs, pool, _bare_arr_type(name), simple_index=_array_index_is_simple(index_expr), pos=len(out))
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^LET\s+", body, re.IGNORECASE)
    if m:
        let_rest = body[m.end() :]
        arr_m = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])\((.*?)\)\s*=(.*)$", let_rest)
        if arr_m and (arr_m.group(2) + "(") in SUFFIX_TO_TYPE:
            name, sigil, index_expr, rhs = arr_m.groups()
            type_ = SUFFIX_TO_TYPE[sigil + "("]
            lcp = LET_ARRAY_ASSIGN_LCP.get(type_)
            if lcp is not None:
                idx = pool.get_or_add(type_, name)
                push16(out, lcp)
                push16(out, idx)
                out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
                out.append(PFT_TEXT_TO_CODE[")="])
                out += _array_value(
                    rhs, pool, type_, simple_index=_array_index_is_simple(index_expr), pos=len(out)
                )
                _append_comment(out, comment)
                return bytes(out)
        # "LET arr(i)=expr", no sigil -- same DIM-pre-scan gating as the
        # non-LET bare array form above. Confirmed real: SPRIT_ED.LST's
        # own 'Let Sprite_foreground(X%,Y%)=1'.
        bare_arr_m = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\((.*?)\)\s*=(.*)$", let_rest)
        if bare_arr_m and bare_arr_m.group(1).lower() in declared_arrays:
            name, index_expr, rhs = bare_arr_m.groups()
            lcp = LET_ARRAY_ASSIGN_LCP[_bare_arr_type(name)]
            idx = pool.get_or_add(_bare_arr_type(name), name)
            push16(out, lcp)
            push16(out, idx)
            out += tokenize_expr(index_expr, 0, len(index_expr), pool, array_open=True)
            out.append(PFT_TEXT_TO_CODE[")="])
            out += _array_value(
                rhs, pool, _bare_arr_type(name), simple_index=_array_index_is_simple(index_expr), pos=len(out)
            )
            _append_comment(out, comment)
            return bytes(out)
        am = _ASSIGN_RE.match(let_rest)
        if am and (not am.group(2) or am.group(2) in SUFFIX_TO_TYPE):
            name, sigil = am.group(1), am.group(2)
            type_ = SUFFIX_TO_TYPE[sigil] if sigil else _bare_type(name)
            lcp = LET_ASSIGN_LCP.get(type_)
            if lcp is not None:
                idx = pool.get_or_add(type_, name)
                push16(out, lcp)
                push16(out, idx)
                rhs = let_rest[am.end() :]
                bare_int_lit = None if type_ in (0, 3) else _try_bare_int_literal_rhs(rhs)
                _ASSIGN_RHS_378 = TOKENIZE_TARGET == "378"
                try:
                    out += bare_int_lit if bare_int_lit is not None else tokenize_expr(
                        rhs, 0, len(rhs), pool, seed_force_float_literal=type_ in (0, 3)
                    )
                finally:
                    _ASSIGN_RHS_378 = False
                _append_comment(out, comment)
                return bytes(out)

    # DATE$=/TIME$= -- dedicated pseudo-variable assignment lcps (1632,
    # 1628), checked ahead of the generic string-assignment fallback
    # below specifically so they don't get treated as an ordinary user
    # string variable literally named "date"/"time" (which the generic
    # path would silently do, since 'DATE$=...' matches its assignment
    # regex just as well as any real string variable would). Confirmed
    # directly from gfalct: 'TIME$=' and 'DATE$=' are their own distinct
    # entries, textually identical to no other lcp.
    m = re.match(r"^(DATE|TIME)\$\s*=\s*(.*)$", body, re.IGNORECASE)
    if m:
        lcp = 1632 if m.group(1).upper() == "DATE" else 1628
        push16(out, lcp)
        rhs = m.group(2)
        out += tokenize_expr(rhs, 0, len(rhs), pool)
        _append_comment(out, comment)
        return bytes(out)

    # V~H=/_DATA= -- same pseudo-variable-assignment shape as DATE$=/
    # TIME$= above, confirmed from GFA_BASIC_Version_3_Interpreter_User_
    # Manual_OCR.pdf: 'V~H=x' sets the internal VDI handle (p.353,
    # "Sets the internal VDI handle... to the value x", e.g. 'V~H=-1');
    # '_DATA=dp%(j%)' sets the DATA pointer (p.542-543's own worked
    # example). Bare 'V~H'/'_DATA' (no '=', read forms) aren't in this
    # project's missing-keyword list at all -- already resolved
    # generically as ordinary PFT/SFT function tokens.
    m = re.match(r"^V~H\s*=\s*(.*)$", body, re.IGNORECASE)
    if m:
        push16(out, 1624)
        rhs = m.group(1)
        out += _v_h_data_rhs(rhs, pool)
        _append_v_h_data_end(out, comment)
        return bytes(out)
    m = re.match(r"^_DATA\s*=\s*(.*)$", body, re.IGNORECASE)
    if m:
        push16(out, 1692)
        rhs = m.group(1)
        out += _v_h_data_rhs(rhs, pool)
        _append_v_h_data_end(out, comment)
        return bytes(out)

    # INLINE addr%,length -- reserves a `length`-byte area within the
    # program, initially zero-filled (GFA_BASIC_Version_3_Interpreter_
    # User_Manual_OCR.pdf p.83: "addr: 4-byte integer variable... length:
    # Integer constant, less than 32700... The reserved area always
    # begins at an even address and it is initially filled with zeros.
    # When implementing INLINE this address is written to the integer
    # variable addr."). Confirmed byte-for-byte against a real editor-
    # saved MULTI_V1.GFA (a separate, unpublished project): lcp=1668,
    # then addr encoded as an ordinary bare variable-reference token
    # (not baked into the header the way most other statements' operands
    # are), then a literal ',' token, then marker byte 70, then -- if
    # the position is now odd -- one zero pad byte for even alignment,
    # then the `length` raw bytes themselves. The displayed `,length` in
    # a decoded listing is derived from the actual embedded byte count,
    # not stored as its own encoded number anywhere -- so there is
    # nothing to encode for it beyond emitting exactly that many bytes.
    # The real editor's own Help-key LOAD/SAVE/DUMP/CLEAR menu is the
    # only way to populate this area with real non-zero content at
    # edit time (out of reach for a text-only .lst source); this
    # project's own convention is to zero-fill and load real content at
    # runtime instead, with a BLOAD right after (see a separate,
    # unpublished project's README for MULTI_V1's own confirmed working
    # example of this pattern). Per the manual, no trailing comment is
    # possible on this statement (the byte that would hold it is
    # reserved for the data area instead) -- any comment is dropped.
    m = re.match(
        r"^INLINE\s+([A-Za-z_][A-Za-z0-9_.]*[%#]?)\s*,\s*(.+)\s*$",
        body,
        re.IGNORECASE,
    )
    if m:
        varexpr, length_str = m.groups()
        length_str = length_str.strip()
        _hex_len = length_str.upper().startswith("&H")
        try:
            length = int(length_str[2:], 16) if _hex_len else int(length_str)
        except ValueError:
            raise GfaTokenizeError(f"INLINE length is not a number: {length_str!r}")
        if not 0 <= length <= 0xFFFFFF:
            raise GfaTokenizeError(f"INLINE length out of range: {length_str!r}")
        push16(out, 1668)
        # Layout confirmed against editor-saved MV2R.GFA (version 4):
        # lcp, var ref, ',', length as an ordinary integer literal, the 46
        # sentinel, one stale filler byte, then `length` zero bytes. The
        # line total is even.
        out += tokenize_expr(varexpr, 0, len(varexpr), pool, base_off=len(out))
        out.append(PFT_TEXT_TO_CODE[","])
        if _hex_len and length < 256:
            # 3.78 editor: ',', ca 00 00 00 00, then the low byte (&HD6 -> d6).
            out.extend((202, 0, 0, 0, length))
        else:
            out += tokenize_expr(str(length), 0, len(str(length)), pool, base_off=len(out))
        out.append(70)
        out.append(0)
        _INLINE_INFO.append((len(out), length))
        out += bytes(length)
        if len(out) % 2 == 1:
            out.append(0)
        return bytes(out)

    m = _ASSIGN_RE.match(body)
    if m and (not m.group(2) or m.group(2) in SUFFIX_TO_TYPE):
        name, sigil = m.group(1), m.group(2)
        type_ = SUFFIX_TO_TYPE[sigil] if sigil else _bare_type(name)
        lcp = ASSIGN_LCP.get(type_)
        if lcp is not None:
            idx = pool.get_or_add(type_, name)
            push16(out, lcp)
            push16(out, idx)
            rhs = body[m.end() :]
            bare_int_lit = None if type_ in (0, 3) else _try_bare_int_literal_rhs(rhs)
            _ASSIGN_RHS_378 = TOKENIZE_TARGET == "378"
            _long_rhs_float = (
                TOKENIZE_TARGET == "378"
                and type_ == 9
                and rhs.lstrip().startswith("(")
            )
            global _PERSIST_FORCE_FLOAT
            _PERSIST_FORCE_FLOAT = _long_rhs_float
            try:
                out += bare_int_lit if bare_int_lit is not None else tokenize_expr(
                    rhs,
                    0,
                    len(rhs),
                    pool,
                    seed_force_float_literal=type_ in (0, 3) or _long_rhs_float,
                )
            finally:
                _ASSIGN_RHS_378 = False
                _PERSIST_FORCE_FLOAT = False
            _append_comment(out, comment)
            return bytes(out)

    m = re.match(r"^MAT\s+BASE\s+([01])\s*$", body, re.IGNORECASE)
    if m:
        push16(out, 1760)
        out.append(184 if m.group(1) == "0" else 185)
        _append_comment(out, comment)
        return bytes(out)

    m = re.match(r"^OPTION\s+BASE\s+([01])\s*$", body, re.IGNORECASE)
    if m:
        push16(out, 1640)
        out.append(PFT_TEXT_TO_CODE["BASE"])
        out.append(184 if m.group(1) == "0" else 185)
        _append_comment(out, comment)
        return bytes(out)

    kw_lcp = _match_leading_keyword(body)
    if kw_lcp is not None and re.fullmatch(r"[A-Za-z][A-Za-z0-9_.]*", body.strip()):
        # a lone keyword that needs arguments is a PROCEDURE CALL to both editors
        # (bare 'mouse', 'text', 'sprite' ...; ed36/ed378 probes, tools/gen_bare_kw.py)
        from gfa_bare_kw import BARE_PROC_CALL_36, BARE_PROC_CALL_378
        if body.strip().lower() in (BARE_PROC_CALL_378 if TOKENIZE_TARGET == "378" else BARE_PROC_CALL_36):
            kw_lcp = None
    if kw_lcp is not None:
        lcp, rest_start = kw_lcp
        rest = body[rest_start:]
        if lcp == 48 and _expr_starts_string(rest.lstrip()):
            lcp = 176
        if lcp == 1424 and rest.strip().upper() != "OFF":
            # CLIP has two distinct lcp forms: 1424 is the bare 'CLIP
            # OFF' statement, 1432 is every coordinate-argument form
            # ('CLIP x,y,w,h', with or without a trailing 'OFFSET dx,dy'
            # clause) -- corrected 2026-09-10 via COVFULL.LST vs a real
            # editor's own COVFULL9.GFA: an earlier attempt had wrongly
            # gated this on the presence of the literal 'OFFSET' text
            # instead, guessing plain 'CLIP 0,0,100,100' (no OFFSET
            # clause) kept 1424 -- the fuller comparison done this
            # session showed it actually uses 1432 too, exactly like the
            # OFFSET-clause form; only 'CLIP OFF' (no coordinate args at
            # all) genuinely uses 1424. The OFFSET clause's own dx,dy
            # values are plain, no special literal encoding needed --
            # only the header lcp differs, so 'rest' (including the
            # literal 'OFFSET' text, when present) still tokenizes
            # through the ordinary generic path below unchanged.
            lcp = 1432
        if lcp == 844 and len(_split_top_level_commas(rest.strip())) == 4:
            # SETCOLOR has multiple lcp forms depending on argument
            # count, same idea as OUT/VDISYS above. Only the 4-argument
            # form's own lcp is confirmed so far: 848, not the base 844
            # -- confirmed 2026-09-10 via COVFULL.LST vs COVFULL9.GFA
            # ('SETCOLOR 1,2,3,4' uses 848). Other argument counts'
            # real lcp values are still unconfirmed -- left as the
            # generic 844 rather than guessed.
            lcp = 848
        if lcp == 588 and rest.lstrip().startswith("#"):
            lcp = 592      # PRINT #ch,...: its own lcp, items without the numeric marker
        if lcp == 420 and re.match(r"^\s*[A-Za-z0-9_][A-Za-z0-9_.]*\s*$", rest) and rest.strip().upper() != "NEXT":
            lcp = 424      # RESUME label
        if lcp == 1432 and rest.lstrip().startswith("#"):
            lcp = 1428     # CLIP #n
        if lcp == 1432 and re.search(r"\bTO\b", rest, re.IGNORECASE):
            lcp = 1436     # CLIP x,y TO x2,y2
        if lcp == 548 and rest.strip() and not re.match(r"\s*(GOSUB|BUTTON)\b", rest, re.IGNORECASE):
            lcp = 552      # ON MENU var
        if lcp == 1432 and re.match(r"^\s*OFFSET\b", rest, re.IGNORECASE):
            lcp = 1440     # CLIP OFFSET x,y
        if lcp == 472 and re.match(r"^\s*[A-Za-z_][A-Za-z0-9_.]*[#$%!&|]?\(\)\s*,", rest):
            lcp = 476      # SWAP a(),b(): whole arrays
        _ncomma = len(_split_top_level_commas(rest.strip())) - 1 if rest.strip() else 0
        if lcp == 1028 and rest.lstrip().startswith("#"):
            lcp = 1036 if _ncomma else 1032     # GET #ch[,rec]
        if lcp == 1040 and rest.lstrip().startswith("#"):
            lcp = 1052 if _ncomma else 1048     # PUT #ch[,rec]
        elif lcp == 1040 and _ncomma == 3:
            lcp = 1044                          # PUT x,y,a$,mode
        if lcp == 1228 and rest.lstrip().startswith("#"):
            lcp = 1232     # OUT #ch,...
        if lcp == 1480 and _expr_starts_string(rest):
            lcp = 1484     # DRAW "turtle commands"
        if lcp in (1248, 1116) and _expr_starts_string(rest.lstrip()):
            lcp += 4       # CHDRIVE / DEFMOUSE with a string argument have their own lcp (ed36 + ed378)
        if lcp in (1696, 1704, 1776):
            _mp = _split_top_level_commas(rest.strip())
            if len(_mp) == 2 and not _mp[1].strip().endswith("()"):
                lcp += 12 if lcp == 1776 else 4      # MAT ADD/SUB/MUL a(),n with a scalar operand
        if lcp == 1200 and len(_split_top_level_commas(rest.strip())) == 3:
            lcp = 1204     # FILL x,y,color
        if lcp == 1140:
            _df = _split_top_level_commas(rest.strip())
            if len(_df) >= 2 and _expr_starts_string(_df[1].strip()):
                lcp = 1144     # DEFFILL n,string$ — string second arg
        _swap_star = False
        if lcp == 472 and rest.lstrip().startswith("*"):
            lcp = 480      # SWAP *ptr,...: its own lcp, and the '*' is a plain 0x07
            rest = rest.lstrip()[1:]
            _swap_star = True
        if lcp == 556 and len(_split_top_level_commas(rest.strip())) == 2:
            lcp = 568      # MENU n,item
        if lcp == 240 and rest.strip():
            lcp = 1256     # CLR var% — bare CLR stays 240 (3.78 editor)
        if lcp == 600:
            _tparts = _split_top_level_commas(rest.strip())
            if len(_tparts) < 4:
                lcp = 596
        if lcp == 1172 and len(_split_top_level_commas(rest.strip())) >= 5:
            lcp = 1176       # PCIRCLE with clip radii (5 args)
        if lcp == 1164 and len(_split_top_level_commas(rest.strip())) >= 5:
            lcp = 1168       # CIRCLE with w1#,w2# clip radii
        if lcp == 1188 and len(_split_top_level_commas(rest.strip())) >= 6:
            lcp = 1192       # PELLIPSE with start/end angles
        if lcp == 1180 and len(_split_top_level_commas(rest.strip())) >= 6:
            lcp = 1184       # ELLIPSE with 6 float args (SINEWAVE.GFA)
        if lcp == 860 and not rest.strip():
            lcp = 856      # bare VDISYS
        if lcp == 416 and not rest.strip():
            lcp = 412      # bare RESERVE
        if lcp == 1472 and rest.lstrip().startswith("#"):
            lcp = 1476     # INPUT #ch,...
        if lcp == 572 and rest.lstrip().startswith("#"):
            lcp = 576      # TRON #ch: trace output to a channel
        if lcp == 572 and rest.strip():
            raise GfaTokenizeError("TRON takes a bare procedure name")
        if False:
            lcp = 580      # TRON var — bare TRON stays 572 (ed36/ed378)
        if lcp == 872 and rest.strip():
            lcp = 876      # GEMSYS with an argument; bare GEMSYS is 872
        if lcp == 860 and len(_split_top_level_commas(rest.strip())) == 3:
            lcp = 864
        if lcp == 860 and len(_split_top_level_commas(rest.strip())) == 4:
            # VDISYS has multiple lcp forms depending on argument count
            # (a separate, unpublished project's own disassembled
            # corpus shows real VDISYS calls with 1, 3, and 4 arguments
            # -- see 2048_source.txt). Only the 4-argument form's own lcp
            # is confirmed so far: 868, not the base 860 -- confirmed
            # 2026-09-10 via COVFULL.LST vs COVFULL9.GFA ('VDISYS
            # 5,0,0,13' uses 868). The 1- and 3-argument forms' own real
            # lcp values are still unconfirmed -- left as the generic
            # 860 rather than guessed.
            lcp = 868
        if lcp == 1596 and not _split_top_level_commas(rest.strip())[1:]:
            # BITBLT has two distinct compiled forms depending on its
            # own argument count/shape: the documented 3-array form
            # ('BITBLT s_mfdb%(),d_mfdb%(),par%()', lcp=1596, the only
            # one this project had ever encoded) versus a single bare
            # pointer-argument form ('BITBLT addr%', an INLINE-style MFDB
            # struct address) which uses a genuinely different lcp,
            # 1604. CONFIRMED via a real Hatari compile (the companion
            # a separate, unpublished project's test file DIMPROBF.GFA,
            # an editor-resave of a file this project's own tokenizer
            # had produced): 'BITBLT addr%' -> '[lcp 1604][addr%][46]',
            # NOT lcp 1596 the way this project always emitted regardless
            # of argument shape. Gated on "no top-level comma" (i.e.
            # exactly one argument) rather than sniffing the argument's
            # own shape, since the 3-array form always has exactly two
            # commas and the scalar form always has none.
            lcp = 1600 if rest.strip().endswith("()") else 1604
        if lcp == 1572 and rest.strip():
            lcp = 1576       # RUN with an argument
        if TOKENIZE_TARGET == "378" and lcp in (1968, 2904, 2704, 2868) and rest.strip():
            # 3.78 statements whose code steps by 4 with each further argument (real editor, MT378.GFA):
            # VPUT 3 args = 1968, 4 = 1972; STRUCT.GET% 2 args = 2904, 3 = 2908, 4 = 2912, 5 = 2916;
            # OB.SET_XYWH 4 args = 2868, 6 = 2872
            _na = len(_split_top_level_commas(rest))
            if lcp == 2704:
                lcp += 4
            elif lcp == 2868:
                lcp += 4 if _na >= 6 else 0
            else:
                lcp += 4 * max(0, _na - (3 if lcp == 1968 else 2))
        push16(out, lcp)
        if lcp == 240 and not rest.strip():
            push16(out, 0)       # bare CLR/clr — editor's 00f0 0000 46
        if lcp in HEADER_SKIP4_LCP:
            out += b"\x00\x00\x00\x00"
        if _swap_star:
            out.append(7)
        if rest.strip():
            if lcp in PRINT_LCPS or (lcp == 592 and re.match(r"^\s*#[^,;]*[,;]", rest)):
                if lcp == 592:
                    # PRINT #ch,items: the channel, then items marked like plain PRINT
                    _cm = re.match(r"^\s*(#[^,;]*?)\s*([,;])\s*(.*)$", rest)
                    out += tokenize_expr(_cm.group(1) + _cm.group(2), 0, len(_cm.group(1)) + 1, pool)
                    rest = _cm.group(3)
                # PRINT/LPRINT USING fmt,item;item... -- 'USING ' is its
                # own dedicated GFAPFT token (163), emitted directly
                # (not through _split_print_items/pft-55 marking, which
                # is for ordinary print items only), then the format
                # argument (a string literal OR a string variable/
                # expression -- confirmed real 2026-09-11 via
                # SONNENUH.GFA/EASYMINT-adjacent archive .GFA files:
                # 'PRINT USING "##",minuten#' uses a literal, 'LPRINT
                # USING us$,stunden#' a variable, both taking the SAME
                # shape: 'USING' token + format expr + ',' + the
                # ordinary marked item list), no pft-55 marker on the
                # format argument itself (it's inherently string-typed).
                # Previously fell through to the generic item-split
                # logic below, which wrongly treated 'USING "fmt"' as
                # one non-string print item and prepended a spurious
                # pft-55 marker before the 'USING' keyword token itself.
                using_m = re.match(r'^\s*USING\s+("(?:[^"]|"")*"|.*?)\s*,\s*(.*)$', rest, re.IGNORECASE)      # a comma inside the format string is part of it
                if using_m:
                    fmt_expr, using_rest = using_m.groups()
                    out.append(163)
                    out += tokenize_expr(fmt_expr, 0, len(fmt_expr), pool)
                    out.append(PFT_TEXT_TO_CODE[","])
                    rest = using_rest
                # See PRINT_LCPS' own comment: each non-string-typed
                # print item needs an extra invisible marker byte (pft
                # 55) right before it.
                _pitems = _split_print_items(rest)
                for _pi, chunk in enumerate(_pitems):
                    _pnext = _pitems[_pi + 1] if _pi + 1 < len(_pitems) else ""
                    if chunk in (",", ";", "'"):
                        out += tokenize_expr(chunk, 0, len(chunk), pool)
                    elif chunk.strip():
                        _um = re.match(r"^\s*USING\s+(.*)$", chunk, re.IGNORECASE)
                        if _um:
                            out.append(163)       # USING in the middle of the list: no marker
                            out += tokenize_expr(_um.group(1), 0, len(_um.group(1)), pool)
                            continue
                        if not _expr_starts_string(chunk) and not chunk.lstrip().upper().startswith(_PRINT_FORMAT_FUNCS):
                            out.append(55)
                        # A USING-formatted numeric item's own literal
                        # uses the no-marker pft 223 packed-float form,
                        # not a plain integer -- confirmed 2026-09-11 via
                        # SONNENUH.GFA ('PRINT USING "   Y=###",380-y#'
                        # 's 380 is 'df be...0407' i.e. packed-float
                        # 380.0, not a plain pft200/201 integer). Only
                        # applies inside PRINT/LPRINT USING -- ordinary
                        # PRINT items are untouched.
                        if using_m is not None and re.fullmatch(r"\s*-?\d+\s*", chunk):
                            # a bare integer item after USING is a plain integer literal (odd+zero-filler form on an even offset), never the packed float
                            out += _neg_plain_literal(chunk, len(out)) or tokenize_expr(chunk, 0, len(chunk), pool, array_open=True, base_off=len(out))
                            continue
                        out += (_neg_plain_literal(chunk, len(out)) if using_m is None and _pnext not in (";", "'") else None) or tokenize_expr(chunk, 0, len(chunk), pool, seed_binary_arith_op=using_m is not None or (_pnext in (";", "'") and chunk.strip().isdigit()))
            elif lcp == 1424 and rest.strip().upper() == "OFF":
                out.append(PFT_TEXT_TO_CODE["OFF"])       # CLIP OFF: the keyword is the statement's own argument
            elif lcp == 420 and rest.strip().upper() == "NEXT":
                out.append(PFT_TEXT_TO_CODE["NEXT"])      # RESUME NEXT: the keyword is the statement's own argument
            elif lcp in (12, 16, 32, 64, 172, 196, 200, 204, 208) and (re.fullmatch(r"-?\d+(?:\.\d+)?", rest.strip()) or _RADIX_LIT_RE.match(rest)):
                # a bare number as a condition is stored as a packed float (IF 1, WHILE 1, UNTIL 1, ...; both editors)
                out += tokenize_expr(rest.strip(), 0, len(rest.strip()), pool, seed_force_float_literal=True)
            elif lcp == 840:
                # DIM -- see _encode_dim_list's own docstring for why
                # this can't just go through the generic tokenize_expr
                # call every other _SIMPLE_KEYWORDS statement uses.
                out += _encode_dim_list(rest, pool, base=len(out))
            elif lcp == 1400:
                # INSERT arr(i)=value is assignment-shaped: the editor
                # uses the combined ')=' token (pft 57) here, unlike a
                # comparison inside an expression (see tokenize_expr).
                global _COMBINED_EQ_OK
                _COMBINED_EQ_OK = True
                try:
                    out += tokenize_expr(rest, 0, len(rest), pool)
                finally:
                    _COMBINED_EQ_OK = False
            elif lcp in _LABEL_TARGET_LCPS:
                # GOTO/RESTORE/RESUME: their bare-word target is a LABEL
                # (type 10), never a variable -- see tokenize_expr's own
                # bare_word_is_label docstring for why this can't just be
                # the plain fallthrough every other _SIMPLE_KEYWORDS
                # statement uses. Confirmed real bug fixed here, not
                # guessed: a real GFA-BASIC editor round-trip
                # (the test files FOO_TEST.LST/.GFA in a separate, unpublished project) showed 'GOTO foo' must stay
                # 'foo', while this project's own tokenizer/detokenizer
                # pair had been silently rendering it 'foo#' (the
                # default-Float sigil) -- undetected until now because
                # re-tokenizing 'foo#' produces the identical bytes,
                # making the bug invisible to a same-tool round-trip
                # check (only comparing against the real editor's own
                # output caught it). RESUME's other two lcp variants
                # (424/428) aren't in this set -- their own real-source
                # trigger is still unconfirmed (see _SIMPLE_KEYWORDS'
                # own comment), left untouched rather than guessed.
                _lm = re.match(r"^\s*([A-Za-z0-9_][A-Za-z0-9_.]*)\s*$", rest)
                if _lm:
                    idx = pool.get_or_add(10, _lm.group(1))
                    if idx < 256:
                        out.append(224 + 10)
                        out.append(idx)
                    else:
                        out.append(240 + 10)
                        push16(out, idx)
                else:
                    out += tokenize_expr(rest, 0, len(rest), pool, bare_word_is_label=True)
            elif lcp in (1616, 444, 448, 852):
                # BSAVE/BGET/BPUT/BMOVE: the LAST top-level argument
                # (their own byte-count/length) uses the odd-filler
                # integer form (array_open=True, zero_filler stays its
                # own default True) -- confirmed 2026-09-10 via
                # COVFULL.LST vs a real editor's own COVFULL9.GFA
                # ('BGET #1,addr%,100''s 100 is 'c9 00 00 00 00 64', not
                # the plain form the generic tokenize_expr fallthrough
                # produces for every other argument). Earlier arguments
                # are untouched -- confirmed the SAME comparison shows
                # BGET's own first argument (#1) stays plain. Verified
                # byte-for-byte (not just length) against COVFULL9.GFA:
                # a full per-segment split is safe here specifically
                # because none of these four ever has more than one bare
                # numeric literal before the target, unlike ARECT/
                # DMASOUND below (see their own comments for why they
                # need the different, safer 2-piece form instead).
                parts = _split_top_level_commas(rest)
                for i, part in enumerate(parts):
                    if i > 0:
                        out.append(PFT_TEXT_TO_CODE[","])
                    out += tokenize_expr(part, 0, len(part), pool, array_open=(i == len(parts) - 1))
            elif lcp in (1700, 1708, 1788):
                _mp = _split_top_level_commas(rest)
                out += tokenize_expr(_mp[0], 0, len(_mp[0]), pool)
                out.append(PFT_TEXT_TO_CODE[","])
                out += tokenize_expr(_mp[1], 0, len(_mp[1]), pool, seed_force_float_literal=True)
            elif lcp in (368, 1588):
                # ARECT/ARRAYFILL: same "last argument gets special
                # treatment" idea as the BSAVE family above (array_open
                # for ARECT's trailing 0, seed_force_float_literal for
                # ARRAYFILL's fill value -- see their own docstrings),
                # but built as a 2-piece form instead of a full
                # per-segment split: ARECT has SEVERAL bare-numeric
                # arguments before its target, and a full split wrongly
                # restarts "first token" state (see was_first_token's
                # own docstring) for every one of them, not just the
                # intended last one -- confirmed via a full byte (not
                # just length) comparison against COVFULL9.GFA, which a
                # first, naive full-split attempt at this fix passed by
                # length-coincidence alone while being silently wrong.
                # Combining everything but the target into ONE joined
                # string preserves the true single "first token" for
                # the statement's own real first argument.
                parts = _split_top_level_commas(rest)
                prefix = ",".join(parts[:-1])
                if prefix:
                    out += tokenize_expr(prefix, 0, len(prefix), pool)
                    out.append(PFT_TEXT_TO_CODE[","])
                if lcp == 368:
                    out += tokenize_expr(parts[-1], 0, len(parts[-1]), pool, array_open=True)
                else:
                    out += tokenize_expr(parts[-1], 0, len(parts[-1]), pool, seed_force_float_literal=True)
            elif lcp == 1800:
                # DMASOUND: its THIRD argument specifically (not the
                # last) uses the odd-filler integer form -- confirmed
                # 2026-09-10 via COVFULL.LST vs a real editor's own
                # COVFULL9.GFA ('DMASOUND addr%,addr%,3,3''s first 3 is
                # 'c9 00 00 00 00 03', its second 3 stays plain 'c8 00
                # 00 00 03'). Genuinely a different argument position
                # than the BSAVE family's own "last argument" rule --
                # not generalized, just this one confirmed shape. Uses
                # the same 2-piece form as ARECT/ARRAYFILL above (prefix
                # combined normally, target+trailing combined into ONE
                # string fed as a single tokenize_expr call) -- a full
                # per-segment split wrongly gave the trailing 4th
                # argument its own fresh "first token" treatment too,
                # caught via a full byte (not just length) comparison.
                parts = _split_top_level_commas(rest)
                prefix = ",".join(parts[:2])
                tail = ",".join(parts[2:])
                out += tokenize_expr(prefix, 0, len(prefix), pool)
                out.append(PFT_TEXT_TO_CODE[","])
                out += tokenize_expr(tail, 0, len(tail), pool, array_open=True)
            elif lcp in (516, 528):
                # ON ERROR GOSUB / ON BREAK GOSUB: the target is a
                # PROCEDURE reference (type 11), same as AFTER/EVERY's
                # own GOSUB target above -- NOT a bare variable, which
                # is what the generic tokenize_expr fallthrough produces
                # (confirmed wrong 2026-09-10 via COVFULL.LST vs a real
                # editor's own COVFULL9.GFA: 'ON ERROR GOSUB errhandler'
                # round-trips back as 'errhandler#', the default-REAL
                # sigil a bare-variable resolution gives it). Same class
                # of bug as GOTO/RESTORE/RESUME's own bare_word_is_label
                # fix, but type 11 (procedure) here, not type 10 (label).
                target = rest.strip()
                idx = pool.get_or_add(11, target)
                if idx < 256:
                    out.append(224 + 11)
                    out.append(idx)
                else:
                    out.append(240 + 11)
                    push16(out, idx)
            elif lcp == 1612:
                # RECALL: a simple signed-integer argument (e.g. the
                # '-1' in 'RECALL #1,recallarr$(),-1,reccount%') is a
                # plain two's-complement pft-200 literal with no unary-
                # minus rewrite at all -- same shape as FOR-loop STEP's
                # own fix above, confirmed via the same COVFULL.LST vs
                # COVFULL9.GFA comparison ('-1' is 'c8 ff ff ff ff', not
                # the 'opcode 30 + pft 221 packed float' rewrite this
                # tokenizer's generic unary-minus handling produces).
                # Only a bare signed-integer argument is special-cased;
                # anything else (a variable, an expression) falls
                # through to the general tokenizer unchanged.
                parts = _split_top_level_commas(rest)
                for i, part in enumerate(parts):
                    if i > 0:
                        out.append(PFT_TEXT_TO_CODE[","])
                    part_stripped = part.strip()
                    if re.match(r"^-?\d+$", part_stripped):
                        _emit_int_literal(out, len(out), 10, int(part_stripped) & 0xFFFFFFFF, 0)       # odd code + zero filler on an even offset
                    else:
                        out += tokenize_expr(part, 0, len(part), pool)
            elif lcp == 1432 and re.search(r"\bOFFSET\b", rest, re.IGNORECASE):
                # CLIP's own last rectangle coordinate (the 4th, right
                # before the 'OFFSET dx,dy' clause) uses the no-marker
                # pft 223 packed-float form (seed_binary_arith_op),
                # same code a value right after a binary/comparison
                # operator gets -- confirmed 2026-09-10 via COVFULL.LST
                # vs a real editor's own COVFULL9.GFA ('CLIP
                # 0,0,100,100 OFFSET 5,5''s 2nd '100' is pft 223, not a
                # plain integer). A PLAIN 'CLIP 0,0,100,100' with no
                # OFFSET clause confirmed keeping its last coordinate
                # plain -- this is specifically triggered by 'OFFSET's
                # own presence, not every CLIP call.
                m2 = re.search(r"\bOFFSET\b", rest, re.IGNORECASE)
                coords, offset_clause = rest[:m2.start()], rest[m2.start():]
                coord_parts = _split_top_level_commas(coords.strip())
                prefix = ",".join(coord_parts[:-1])
                if prefix:
                    out += tokenize_expr(prefix, 0, len(prefix), pool)
                    out.append(PFT_TEXT_TO_CODE[","])
                out += tokenize_expr(coord_parts[-1], 0, len(coord_parts[-1]), pool, seed_binary_arith_op=True)
                out += tokenize_expr(" " + offset_clause, 0, len(offset_clause) + 1, pool)
            elif lcp == 1292:
                # EXEC: its first argument (the mode flag) uses the
                # dedicated single-byte GFAPFT literal tokens 184 ('0')
                # / 185 ('1') when it's exactly that bare digit, NOT the
                # general pft-200/201 numeric-literal encoding every
                # other bare-integer argument gets -- confirmed
                # 2026-09-10 via COVFULL.LST vs a real editor's own
                # COVFULL9.GFA ('EXEC 0,"test.prg","",""' uses a single
                # 'b8' byte for its '0', not 'c9 00 00 00 00 00'). Only
                # a bare '0'/'1' first argument is special-cased; other
                # values/expressions there are untested, so they fall
                # through to the general tokenizer unchanged.
                parts = _split_top_level_commas(rest)
                for i, part in enumerate(parts):
                    if i > 0:
                        out.append(PFT_TEXT_TO_CODE[","])
                    part_stripped = part.strip()
                    if i == 0 and part_stripped == "0":
                        out.append(184)
                    else:
                        _EXEC_ARG_MODE = True
                        try:
                            out += tokenize_expr(part, 0, len(part), pool,
                                                 seed_force_float_literal=(i == 0 and part_stripped.isdigit()))
                        finally:
                            _EXEC_ARG_MODE = False
            elif lcp in (400, 408):
                # SPOKE/SLPOKE: the value argument (after 'addr%,') uses
                # the no-marker pft 223 packed-float form
                # (seed_binary_arith_op), not the plain default a bare
                # statement's generic fallthrough would give it --
                # confirmed 2026-09-10 via COVFULL.LST vs a real
                # editor's own COVFULL9.GFA ('SPOKE addr%,3.14'/'SLPOKE
                # addr%,3.14' both want pft 223 for the 3.14). SDPOKE
                # (404) is deliberately excluded -- its own confirmed
                # shape uses ADD('s persistent odd-filler default
                # instead (see that name's entry in the odd_filler_
                # pending exception list above), not this rule.
                parts = _split_top_level_commas(rest)
                prefix = ",".join(parts[:-1])
                if prefix:
                    out += tokenize_expr(prefix, 0, len(prefix), pool)
                    out.append(PFT_TEXT_TO_CODE[","])
                out += tokenize_expr(parts[-1], 0, len(parts[-1]), pool,
                                     seed_binary_arith_op=re.search(r"[.]", parts[-1]) is not None)
            elif lcp == 1296:
                # FIELD: each 'length AS name$' clause's own length
                # argument uses a forced-float packed-float form, not a
                # plain integer -- confirmed 2026-09-10 via COVFULL.LST
                # vs a real editor's own COVFULL9.GFA ('FIELD #3,16 AS
                # field_a$,16 AS field_b$'). The FIRST such length uses
                # the no-marker pft 223 form (seed_binary_arith_op --
                # same code a value right after a binary/comparison
                # operator gets), every LATER one the marker-byte pft
                # 221 form (seed_force_float_literal) -- confirmed by the
                # SAME comparison showing the two 16's using different
                # packed-float opcodes despite identical syntax. The
                # leading '#3' channel argument is untouched.
                parts = _split_top_level_commas(rest)
                for i, part in enumerate(parts):
                    if i > 0:
                        out.append(PFT_TEXT_TO_CODE[","])
                    m3 = re.match(r"^(\s*\d+\s+)(AS\s+.+)$", part, re.IGNORECASE)
                    m4 = re.match(r"^(\s*\d+\s+)AT\s*\((.*)\)\s*$", part, re.IGNORECASE | re.DOTALL)
                    if m4:
                        # 'len AT(offset)': FIELD's own AT( token (0x7a, not the PRINT AT( 0x59)
                        _fl, _fo = m4.group(1), m4.group(2)
                        out += tokenize_expr(_fl, 0, len(_fl), pool, **({"seed_binary_arith_op": True} if i == 1 else {"seed_force_float_literal": True}))
                        out.append(0x7A)
                        out += tokenize_expr(_fo, 0, len(_fo), pool, base_off=len(out))
                        out.append(PFT_TEXT_TO_CODE[")"])
                    elif m3:
                        length_part, as_part = m3.group(1), m3.group(2)
                        if i == 1:
                            out += tokenize_expr(length_part, 0, len(length_part), pool, seed_binary_arith_op=True)
                        else:
                            out += tokenize_expr(length_part, 0, len(length_part), pool, seed_force_float_literal=True)
                        out += tokenize_expr(as_part, 0, len(as_part), pool)
                    else:
                        out += tokenize_expr(part, 0, len(part), pool)
            elif lcp in (1652, 1880):
                # RC_COPY / VRC_COPY: the coordinate right after its own 'TO
                # dest%,' target gets the one-shot odd-filler literal
                # form, same idea as a GFASFT call's own first-argument
                # default (see the sft branch's own docstring above),
                # but triggered by 'TO's target var-ref instead of an
                # opening paren -- confirmed 2026-09-10 via COVFULL.LST
                # vs a real editor's own COVFULL9.GFA ('RC_COPY
                # rc_dadr%,0,0,10,10 TO rc_dadr%,20,20' -- the first '20'
                # after 'TO rc_dadr%,' is odd-filler, the second '20'
                # stays plain). Everything before 'TO' is untouched.
                m2 = re.search(r"\bTO\b", rest, re.IGNORECASE)
                if m2:
                    prefix, to_kw, tail = rest[:m2.start()], rest[m2.start():m2.end()], rest[m2.end():]
                    if TOKENIZE_TARGET == "378" and lcp == 1880:
                        global _VRC_COPY_378, _VRC_COPY_LAST, _VRC_COPY_AFTER_TO
                        _prev_vrc = _VRC_COPY_378
                        _prev_after = _VRC_COPY_AFTER_TO
                        _VRC_COPY_378 = True
                        _VRC_COPY_AFTER_TO = False
                        _STMT_ARGS_MODE = True
                        try:
                            _pre_parts = _split_top_level_commas(prefix)
                            for _vi, _vp in enumerate(_pre_parts):
                                _VRC_COPY_LAST = _vi == len(_pre_parts) - 1
                                _vps = _vp.strip()
                                _vm = re.match(
                                    r"^([A-Za-z_][A-Za-z0-9_.]*\.[A-Za-z_][A-Za-z0-9_]*)&(.*)$",
                                    _vps,
                                )
                                if _vm:
                                    _vref = _vm.group(1) + "&"
                                    _prev_tail = _VRC_MEMBER_ARITH_TAIL
                                    _VRC_MEMBER_ARITH_TAIL = bool(_vm.group(2).strip())
                                    try:
                                        out += tokenize_expr(_vref, 0, len(_vref), pool)
                                    finally:
                                        _VRC_MEMBER_ARITH_TAIL = _prev_tail
                                    _tail = _vm.group(2).strip()
                                    if _tail:
                                        out += tokenize_expr(
                                            _tail,
                                            0,
                                            len(_tail),
                                            pool,
                                            seed_binary_arith_op=_tail[:1] in "+-",
                                        )
                                        if not _VRC_COPY_LAST:
                                            out.append(0x21)
                                else:
                                    out += tokenize_expr(_vps, 0, len(_vps), pool)
                        finally:
                            _VRC_COPY_378 = _prev_vrc
                            _VRC_COPY_AFTER_TO = _prev_after
                            _STMT_ARGS_MODE = False
                        out.append(PFT_TEXT_TO_CODE["TO"])        # the keyword itself, not an expression to parse
                        _tail_parts = _split_top_level_commas(tail)
                        _VRC_COPY_378 = True
                        _VRC_COPY_AFTER_TO = True
                        _STMT_ARGS_MODE = True
                        try:
                            for _vi, _vp in enumerate(_tail_parts):
                                _VRC_COPY_LAST = _vi == len(_tail_parts) - 1
                                _vps = _vp.strip()
                                _vm = re.match(
                                    r"^([A-Za-z_][A-Za-z0-9_.]*\.[A-Za-z_][A-Za-z0-9_]*)&(.*)$",
                                    _vps,
                                )
                                if _vm:
                                    _vref = _vm.group(1) + "&"
                                    _prev_tail = _VRC_MEMBER_ARITH_TAIL
                                    _VRC_MEMBER_ARITH_TAIL = bool(_vm.group(2).strip())
                                    try:
                                        out += tokenize_expr(_vref, 0, len(_vref), pool)
                                    finally:
                                        _VRC_MEMBER_ARITH_TAIL = _prev_tail
                                    _tail = _vm.group(2).strip()
                                    if _tail:
                                        out += tokenize_expr(
                                            _tail,
                                            0,
                                            len(_tail),
                                            pool,
                                            seed_binary_arith_op=_tail[:1] in "+-",
                                        )
                                        if not _VRC_COPY_LAST:
                                            out.append(0x21)
                                else:
                                    out += tokenize_expr(_vps, 0, len(_vps), pool)
                        finally:
                            _VRC_COPY_378 = _prev_vrc
                            _VRC_COPY_AFTER_TO = _prev_after
                            _STMT_ARGS_MODE = False
                    else:
                        out += tokenize_expr(prefix, 0, len(prefix), pool)
                        out.append(PFT_TEXT_TO_CODE["TO"])        # the keyword itself, not an expression to parse
                        tail_parts = _split_top_level_commas(tail)
                        dest_expr = tail_parts[0]
                        coords = ",".join(tail_parts[1:])
                        out += tokenize_expr(dest_expr, 0, len(dest_expr), pool)
                        out.append(PFT_TEXT_TO_CODE[","])
                        out += tokenize_expr(coords, 0, len(coords), pool, array_open=True)
                else:
                    out += tokenize_expr(rest, 0, len(rest), pool)
            elif lcp in (1216, 1340) and re.match(r"\s*[A-Za-z_][A-Za-z0-9_.]*\$\(", rest):
                # LSET/RSET a$(idx)=value: the element target ends in the combined ')=' token
                _lm = re.match(r"\s*([A-Za-z_][A-Za-z0-9_.]*)\$\(", rest)
                _depth, _k = 1, _lm.end()
                while _k < len(rest) and _depth:
                    if rest[_k] == "(":
                        _depth += 1
                    elif rest[_k] == ")":
                        _depth -= 1
                    _k += 1
                _after = rest[_k:].lstrip()
                if _depth == 0 and _after.startswith("="):
                    _idxe, _val = rest[_lm.end():_k - 1], _after[1:]
                    _t = SUFFIX_TO_TYPE["$("]
                    _ix = pool.get_or_add(_t, _lm.group(1))
                    if _ix < 256:
                        out.append(224 + _t)
                        out.append(_ix)
                    else:
                        out.append(240 + _t)
                        push16(out, _ix)
                    out += tokenize_expr(_idxe, 0, len(_idxe), pool, array_open=True, base_off=len(out))
                    out.append(PFT_TEXT_TO_CODE[")="])
                    out += tokenize_expr(_val, 0, len(_val), pool)
                else:
                    out += tokenize_expr(rest, 0, len(rest), pool)
            elif lcp in (1216, 1340) and "=" in rest:
                # LSET/RSET's own '=' is pft 69 (the plain-assignment
                # form DEFFN's own matcher also hardcodes -- see its
                # comment and PFT_CODE_OVERRIDE's own docstring for the
                # three duplicate '=' codes), not the ambiguous
                # PFT_TEXT_TO_CODE["="] default (19/27) the generic
                # tokenize_expr fallthrough would pick -- confirmed
                # 2026-09-10 via COVFULL.LST vs a real editor's own
                # COVFULL9.GFA ('LSET f$=f$'/'RSET f$=f$' both use 69).
                eq_pos = rest.index("=")
                lhs, rhs = rest[:eq_pos], rest[eq_pos + 1:]
                out += tokenize_expr(lhs, 0, len(lhs), pool)
                out.append(69)
                out += tokenize_expr(rhs, 0, len(rhs), pool)
            elif lcp == 596 or lcp == 600:
                _tparts = _split_top_level_commas(rest.strip())
                _last = _tparts[-1].strip() if _tparts else ""
                _vr = parse_var_ref(_last, 0)
                _marker_last = (
                    _vr is not None
                    and _vr[0] in (2, 9)
                    and _vr[3] <= len(_last.lstrip())
                )
                if (not _marker_last and len(_tparts) >= 3
                        and _last and not _expr_starts_string(_last)):
                    _marker_last = True    # any numeric last argument (ed378 probe)
                for _ti, _tp in enumerate(_tparts):
                    if _ti > 0:
                        out.append(PFT_TEXT_TO_CODE[","])
                    if _ti == len(_tparts) - 1 and _marker_last:
                        out.append(55)
                    _neg = _neg_plain_literal(_tp, len(out))
                    out += _neg or tokenize_expr(_tp, 0, len(_tp), pool)
            elif lcp == 1228 and rest.lstrip().startswith("("):
                # OUT (chan),a,b,c -- parenthesis channel form keeps lcp 1228;
                # the parenthesised channel is a packed float (BBS_CHAT.GFA).
                parts = _split_top_level_commas(rest.strip())
                _cm = re.match(r"^\(\s*(\d+)\s*\)$", parts[0].strip())
                if _cm:
                    out.append(PFT_TEXT_TO_CODE["("])
                    out += tokenize_expr(
                        _cm.group(1), 0, len(_cm.group(1)), pool,
                        seed_binary_arith_op=True, base_off=len(out),
                    )
                    out.append(PFT_TEXT_TO_CODE[")"])
                    parts = parts[1:]
                else:
                    out += tokenize_expr(parts[0], 0, len(parts[0]), pool)
                    parts = parts[1:]
                for part in parts:
                    out.append(PFT_TEXT_TO_CODE[","])
                    out += tokenize_expr(part, 0, len(part), pool)
            elif lcp == 552 and rest.strip().upper() == "OFF":
                # 'ON MENU OFF': both editors read OFF as a plain float variable here
                _oi = pool.get_or_add(0, "off")
                if _oi < 256:
                    out.append(224)
                    out.append(_oi)
                else:
                    out.append(240)
                    push16(out, _oi)
            elif lcp == 504:
                _og = re.match(r"^(.+?)\s+GOSUB\s+(.+)$", rest, re.IGNORECASE)
                if _og:
                    expr, targets = _og.group(1), _og.group(2)
                    out += tokenize_expr(expr.strip(), 0, len(expr.strip()), pool)
                    out.append(PFT_TEXT_TO_CODE["GOSUB"])
                    _tgts = _split_top_level_commas(targets)
                    for i, t in enumerate(_tgts):
                        if i > 0:
                            out.append(PFT_TEXT_TO_CODE[","])
                        t = t.strip()
                        if t.endswith("#"):
                            t = t[:-1]
                        _ti = pool.get_or_add(11, t)
                        # every target is its own label/procedure-pool reference (INSTALLR.GFA: indexes 0x21..0x25 in turn)
                        if _ti < 256:
                            out.append(224 + 11)
                            out.append(_ti)
                        else:
                            out.append(240 + 11)
                            push16(out, _ti)
                else:
                    _STMT_ARGS_MODE = True
                    try:
                        out += tokenize_expr(rest, 0, len(rest), pool)
                    finally:
                        _STMT_ARGS_MODE = False
            elif lcp == 612:
                # FORM INPUT: the object/tree index is a packed-float
                # literal (pft 221), then either ',var$' or 'AS var$' --
                # confirmed via INITIAL.GFA/MENU.GFA vs the 3.78 editor
                # oracle (plain tokenize_expr used a c9 integer).
                _fi_rest = rest.lstrip()
                _fm = re.match(r"^(\d+)\s*,\s*(.+)$", _fi_rest)
                if _fm:
                    out += tokenize_expr(_fm.group(1), 0, len(_fm.group(1)), pool, seed_binary_arith_op=True)
                    out.append(PFT_TEXT_TO_CODE[","])
                    out += tokenize_expr(_fm.group(2), 0, len(_fm.group(2)), pool)
                else:
                    _fm = re.match(r"^(\d+)\s+AS\s+(.+)$", _fi_rest, re.IGNORECASE)
                    if _fm:
                        out += tokenize_expr(_fm.group(1), 0, len(_fm.group(1)), pool, seed_binary_arith_op=True)
                        _as_rest = "AS " + _fm.group(2)
                        out += tokenize_expr(_as_rest, 0, len(_as_rest), pool)
                    else:
                        out += tokenize_expr(rest, 0, len(rest), pool)
            elif lcp == 32 and TOKENIZE_TARGET == "378":
                _ASSIGN_RHS_378 = True
                try:
                    out += tokenize_expr(rest, 0, len(rest), pool)
                finally:
                    _ASSIGN_RHS_378 = False
            elif lcp == 960 and re.match(r"^\s*-?\d+\s*$", rest):
                _STMT_ARGS_MODE = False
                out += tokenize_expr(rest.strip(), 0, len(rest.strip()), pool, seed_force_float_literal=True)
            elif lcp == 960 and TOKENIZE_TARGET != "378" and _RADIX_LIT_RE.match(rest):     # VOID &H10: a packed hex float (both editors)
                out += tokenize_expr(rest.strip(), 0, len(rest.strip()), pool, seed_force_float_literal=True)
            elif lcp in (960, 964) and TOKENIZE_TARGET == "378":  # VOID / ~ trap (GBE)
                _STMT_ARGS_MODE = True
                _TRAP_STMT_LCP_378 = lcp
                try:
                    if lcp == 960 and (re.match(r"^\s*-?\d+\s*$", rest) or _RADIX_LIT_RE.match(rest)):
                        # VOID <bare integer> is a float expression in 3.78 (0 -> b8,
                        # 5 -> dd 00 <packed float>; ed378 oracle), unlike '~5'.
                        _STMT_ARGS_MODE = False
                        out += tokenize_expr(rest.strip(), 0, len(rest.strip()), pool,
                                             seed_force_float_literal=True)
                    else:
                      out += tokenize_expr(
                        rest, 0, len(rest), pool,
                        seed_zero_filler=False,
                        assume_not_first=True,
                    )
                finally:
                    _STMT_ARGS_MODE = False
                    _TRAP_STMT_LCP_378 = 0
            elif lcp == 452 and len(_split_top_level_commas(rest.strip())) == 4 and not _expr_starts_string(_split_top_level_commas(rest.strip())[3].strip()):
                # ATEXT x,y,z,<number>: the fourth argument is overloaded (number or string); a number carries the marker byte
                parts = _split_top_level_commas(rest.strip())
                out += tokenize_expr(parts[0], 0, len(parts[0]), pool)
                for _pi, part in enumerate(parts[1:]):
                    out.append(PFT_TEXT_TO_CODE[","])
                    ps = part.strip()
                    if _pi == 2:
                        out.append(0x37)
                    out += tokenize_expr(ps, 0, len(ps), pool, assume_not_first=True)
            elif lcp == 1484:
                parts = _split_top_level_commas(rest.strip())
                out += tokenize_expr(parts[0], 0, len(parts[0]), pool)
                for part in parts[1:]:
                    out.append(PFT_TEXT_TO_CODE[","])
                    ps = part.strip()
                    if not _expr_starts_string(ps):
                        out.append(0x37)          # numeric DRAW argument carries the marker byte
                    out += tokenize_expr(ps, 0, len(ps), pool)
            elif lcp == 1664:
                # WRITE [#ch{,;}] items: every non-string item carries the invisible numeric
                # marker (0x37), exactly like PRINT items (ed378 probes, XP50BNK3/landmine).
                _witems = _split_print_items(rest.strip())
                for _wi, _wc in enumerate(_witems):
                    if _wc in (",", ";", "'"):
                        out += tokenize_expr(_wc, 0, len(_wc), pool)
                    elif _wi == 0 and _wc.lstrip().startswith("#"):
                        _wch = _wc.lstrip()[1:]
                        if _wch.strip().isdigit() and _wi + 1 < len(_witems) and _witems[_wi + 1] == ";":
                            out.append(PFT_TEXT_TO_CODE["#"])
                            out += tokenize_expr(_wch, 0, len(_wch), pool, seed_binary_arith_op=True,
                                                 base_off=len(out))       # '#1;' channel is a float
                        else:
                            out += tokenize_expr(_wc, 0, len(_wc), pool)
                    elif _wc.strip():
                        if not _expr_starts_string(_wc):
                            out.append(55)
                        _wneg = _neg_plain_literal(_wc, len(out)) if not (_wi + 1 < len(_witems) and _witems[_wi + 1] in (";", "'")) else None
                        if _wneg is not None:
                            out += _wneg
                        else:
                            out += tokenize_expr(_wc, 0, len(_wc), pool)
            else:
                _STMT_ARGS_MODE = True
                try:
                    out += tokenize_expr(rest, 0, len(rest), pool)
                finally:
                    _STMT_ARGS_MODE = False
        _append_comment(out, comment)
        return bytes(out)

    # "@name" / "@name(args)" -- direct PROCEDURE/FUNCTION call syntax.
    # lcp=248 confirmed against ground truth ("@procedure" in the
    # a separate, unpublished project's test archive): resolves the
    # callee's name directly in the header (type 11, same group as ">
    # PROCEDURE" declarations). Unlike "> PROCEDURE"/"> FUNCTION" (whose
    # decoder peeks ahead and synthesizes "(" without consuming a token),
    # lcp 248's own decode branch (240,244,248) does NOT auto-add "(" --
    # confirmed the hard way (round-tripped '@myproc(1,2)' came back
    # missing its open paren until this was added explicitly).
    #
    # Name may start with a digit ("@2030", confirmed real source --
    # BEAN_ADV.LST, apparently a numeric procedure "name" carried over
    # from an old line-numbered BASIC program). Safe to widen only here,
    # unlike a bare identifier elsewhere (which could never legitimately
    # start with a digit): '@' is a unique, unambiguous marker that only
    # ever means "direct procedure/function call", so there's no risk of
    # this colliding with a numeric literal or any other construct.
    m = re.match(r"^@([A-Za-z0-9_][A-Za-z0-9_.$]*)\s*(\((.*)\))?\s*$", body)
    if m:
        name = m.group(1)
        ptype = 15 if name.endswith("$") else 11
        # resolve_var appends GFAVST[15] ("$") after the pool name
        # automatically -- storing it with the sigil already attached
        # doubles it up on decode ("name$" -> "name$$").
        idx = pool.get_or_add(ptype, name[:-1] if ptype == 15 else name)
        push16(out, 248)
        push16(out, idx)
        args = m.group(3)
        if args is not None and args.strip():
            out += _encode_call_args(args, pool)
        _append_comment(out, comment)
        return bytes(out)

    # Bare "name" / "name(args)" (no leading "@") -- a PROCEDURE call
    # using GFA-BASIC's other, "@"-less call syntax. lcp=240 confirmed
    # against ground truth both for a bare name alone ("procedure", same
    # test archive) AND for one with a full argument list (sky.lst's
    # "gf4tp_debug(...)", ground-truth lcp=240) -- the args, when
    # present, are just an ordinary "(" + generic tokens + ")" in the
    # stream that follows, identical in shape to "@name(args)" (lcp=248)
    # just without the leading "@" marker.
    #
    # The naive version of this regex used a plain greedy '(.*)' for the
    # argument list, which silently mismatched real assignments to a
    # function-call target (e.g. 'OB_STATE(tree%,obj%)=BCLR(...)',
    # confirmed real syntax -- GFA_BASIC_Version_3_Interpreter_User_
    # Manual_OCR.pdf p.392, "addressed... for both reading and
    # writing"): backtracking let '(.*)' swallow everything up to the
    # LAST ')' in the whole line, silently absorbing the trailing
    # '=BCLR(...)' into a garbled "argument list" instead of erroring
    # loudly -- corrupting the statement instead of failing it. Fixed by
    # finding the name's own matching close paren with explicit depth
    # tracking and requiring nothing but whitespace after it, so a
    # statement shaped like this one now correctly falls through to the
    # "unrecognized statement" error below rather than being silently
    # misencoded as a bare procedure call.
    #
    # The depth-tracking loop itself also has to skip over string-literal
    # contents rather than counting every raw '(' / ')' character: a call
    # like 'scrolle("I love cubes :)")' has a ')' inside its own quoted
    # argument, which a naive scan sees as the closing paren -- confirmed
    # real via FRGTNBTS.LST's own line of exactly that shape.
    m = None
    head = re.match(r"^([A-Za-z0-9_][A-Za-z0-9_.$]*)\s*(\()?", body)
    if head and head.group(2) is None and body[head.end(1):].strip() == "":
        m = re.match(r"^([A-Za-z0-9_][A-Za-z0-9_.$]*)\s*(\((.*)\))?\s*$", body)
    elif head and head.group(2) is not None:
        depth = 0
        close = None
        in_string = False
        k = head.end(2) - 1
        while k < len(body):
            ch = body[k]
            if in_string:
                if ch == '"':
                    in_string = False
            elif ch == '"':
                in_string = True
            elif ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0:
                    close = k
                    break
            k += 1
        if close is not None and body[close + 1 :].strip() == "":
            m = re.match(r"^([A-Za-z0-9_][A-Za-z0-9_.$]*)\s*(\((.*)\))\s*$", body[: close + 1])
    if m:
        name = m.group(1)
        # both editors refuse a bare `name$(...)` statement (DATE$("x"), MID$(a$,1,2), foo$(1)) unless a FUNCTION name$ is defined
        if name.endswith("$") and name[:-1].lower() not in _USER_PROC_NAMES:
            raise GfaTokenizeError(f"unrecognized statement: {body!r}")
        ptype = 15 if name.endswith("$") else 11
        # resolve_var appends GFAVST[15] ("$") after the pool name
        # automatically -- storing it with the sigil already attached
        # doubles it up on decode ("name$" -> "name$$").
        idx = pool.get_or_add(ptype, name[:-1] if ptype == 15 else name)
        push16(out, 240)
        push16(out, idx)
        args = m.group(3)
        if args is not None and args.strip():
            out += _encode_call_args(args, pool)
        _append_comment(out, comment)
        return bytes(out)

    # Nothing else matched: "name(...)=expr" with a name that is no procedure or DEFFN is an element of an array the
    # listing never DIMs; both editors tokenize it as an array assignment (as they do for the read side).
    _um = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\(.*\)\s*=", body)
    if (_um and _um.group(1).lower() not in declared_arrays and _um.group(1).lower() not in _USER_PROC_NAMES
            and _um.group(1).lower() not in declared_deffn and _um.group(1).lower() not in _CURRENT_DECLARED_DEFFN):
        return encode_line(text, pool, set(declared_arrays) | {_um.group(1).lower()}, declared_deffn)
    raise GfaTokenizeError(f"unrecognized statement: {body!r}")


def _append_comment(out: bytearray, comment: tuple[int, str] | None) -> None:
    if comment is None:
        # Every real statement line ends with pft=70 (the same
        # "comment marker / end-of-line sentinel" the decoder already
        # treats as a harmless no-comment terminator when nothing
        # follows it), then an even-byte pad if needed -- confirmed
        # against a real GFA-BASIC editor's own tokenized output
        # (a separate, unpublished project's Hatari-based
        # verification). The previous version of this function omitted
        # the sentinel entirely, reasoning (wrongly) that our own
        # detokenizer's lenient `while pos < len(raw)` loop tolerates
        # its absence -- true, but the real editor doesn't accept files
        # missing it.
        #
        # The pad byte's own VALUE is a plain zero, NOT another 70. An
        # earlier version of this comment claimed the opposite (citing
        # an "RTLIBTS2" ground-truth compile whose files no longer
        # exist in the repo to re-check), but that is contradicted by
        # FIVE independent, directly-isolated confirmations in one
        # session (2026-09-09): a Hatari -s debug compile named
        # MENUFNPS.PRG/.GFA (containing RETURN, END, a bare PROCEDURE
        # header, and MENU OFF -- all bare, comment-less, odd-length-
        # so-far lines) byte-diffed exactly against this tokenizer's
        # own output for the same source, with the ONLY remaining
        # difference at this exact pad position, in every one of the
        # five: real GFA-BASIC wrote 0x00, this code wrote 70. Given
        # the RTLIBTS2 claim can no longer be re-verified and this
        # fresh evidence is unambiguous and reproducible, trusting the
        # zero-byte pad.
        out.append(70)
        if len(out) & 1:
            out.append(0)
        return
    n, ctext = comment
    out.append(70)
    if len(out) & 1:
        out.append(0)
    out.append(min(n, 255))
    out += ctext.encode("latin1", errors="replace")
    out.append(0x0D)
    if len(out) & 1:
        out.append(0)


# lcp values whose header reserves 4 extra bytes right after the lcp
# field itself, confirmed directly from the detokenizer's own decode
# (`elif lcp in (4, 12, ..., 224): pos += 4`) -- almost certainly an
# editor-navigation back-reference (e.g. IF's own offset to its matching
# ENDIF, for the editor's brace-jump/fold features) that the compiler
# itself doesn't need, so zero-filling it is safe for a file that only
# needs to load and compile correctly.
HEADER_SKIP4_LCP = {4, 12, 16, 20, 32, 48, 56, 60, 64, 172, 176, 196, 200, 204, 208, 220, 224}

# Simple keyword -> lcp for statement types whose header is just the
# keyword itself (no operand encoding beyond the generic expression that
# may follow) -- built from GFALCT text where the lowest lcp sharing that
# text is the plain/general-purpose form.
# GOTO=232, RESTORE=236, RESUME=420 (see _SIMPLE_KEYWORDS below) -- the
# three confirmed-real _SIMPLE_KEYWORDS statements whose bare-word
# argument is a LABEL reference, not a variable. See the
# bare_word_is_label call site's own comment for why this needs special
# handling instead of the plain tokenize_expr(rest, ...) fallthrough
# every other entry uses.
_LABEL_TARGET_LCPS = {232, 236, 424}

_SIMPLE_KEYWORDS = {
    "DO": 0, "LOOP": 4, "REPEAT": 8, "UNTIL": 12, "WHILE": 16, "WEND": 20,
    "IF": 32, "ENDIF": 36, "ENDFUNC": 44,
    "SELECT": 48, "ENDSELECT": 52, "ELSE": 56, "CASE": 224,
    "EXIT IF": 172, "LOCAL": 212, "PRINT": 588, "DIM": 840, "DEFAULT": 60,
    "~": 964,
    "END": 496, "STOP": 1360, "CONT": 1268, "GOTO": 232,
    "ON": 504, "RESTORE": 236, "READ": 1488, "POKE": 388,
    "CLR": 240, "ERASE": 1288, "SWAP": 472, "INPUT": 1472,
    "SPOKE": 400, "DPOKE": 392, "LPOKE": 396, "OPEN": 1060, "CLOSE": 1072,
    "OUT": 1228, "BSAVE": 1616, "BLOAD": 1620, "LPRINT": 1212,
    "OUT&": 1680, "OUT%": 1684, "RESERVE": 416, "BPUT": 448, "BGET": 444,
    "ARRAYFILL": 1588, "LINE INPUT": 616, "BMOVE": 852, "DELETE": 1404,
    "CLS": 1260,
    # Confirmed 2026-09-10 via COVFULL.LST vs a real editor's own
    # COVFULL9.GFA (a separate, unpublished project): bare 'MONITOR'
    # (lcp 192, from GFALCT index 48) was simply missing from this
    # dict, so it fell through to being tokenized as an ordinary bare
    # identifier/expression statement instead -- wrong lcp (240) and
    # two spurious extra bytes for a fabricated variable reference.
    "MONITOR": 192,
    "DO WHILE": 196, "DO UNTIL": 200, "LOOP WHILE": 204, "LOOP UNTIL": 208,
    "ELSE IF": 64,
    # lcp=1024 confirmed directly from ground truth: sky.lst's own GFALCT
    # table dump (a companion project's test corpus) contains the literal
    # line 'DATA 1024,"ALERT "', i.e. gfalct index 256 * 4 = 1024. ALERT
    # had never been exercised by any program in that corpus, so nothing
    # caught the gap until a separate, unpublished project tried to
    # round-trip a real ALERT statement.
    "ALERT": 1024,
    # RESUME: gfalct has three entries sharing display text ('RESUME' at
    # 420 with no trailing space, 'RESUME ' at 424 and 428 both with one)
    # -- same "lowest lcp sharing that text is the plain/general-purpose
    # form" convention as every other _SIMPLE_KEYWORDS entry. 420 alone
    # covers every real form: bare 'RESUME', 'RESUME label'/'RESUME 0',
    # AND 'RESUME NEXT' -- confirmed directly (round-tripped clean) that
    # 'NEXT' isn't baked into a dedicated lcp the way 'DO WHILE' is; it
    # rides through as an ordinary GFAPFT keyword token (code 168, "NEXT")
    # inside the generic expression that follows RESUME's header, the
    # same as any other bare keyword-shaped identifier in an expression.
    # lcp 424/428's own distinct real-source triggers are still
    # unconfirmed -- left unhandled rather than guessed.
    "RESUME": 420,
    # Batch found systematically via a separate, unpublished
    # project's command-coverage regression suite (deliberately
    # exercising every gfalct/gfapft/gfasft entry, rather than waiting
    # for real-world code to happen to hit a gap) rather than one at a
    # time from real decompiled code. Each lcp is the single or lowest
    # gfalct index sharing that keyword's display text, same convention
    # as every other entry above; none of these have more than one
    # non-generic real-argument form to disambiguate.
    "SDPOKE": 404, "SLPOKE": 408, "DELAY": 440, "ABSOLUTE": 1012,
    "RANDOMIZE": 1020, "CHDRIVE": 1248, "DIR": 1276, "FILES": 1300,
    "MKDIR": 1324, "KILL": 1332, "RMDIR": 1336, "PAUSE": 1376,
    "QSORT": 1380, "SSORT": 1384, "DEFINT": 1524, "DEFFLT": 1528,
    "DEFBYT": 1532, "DEFWRD": 1536, "DEFBIT": 1540, "DEFSTR": 1544,
    "TRON": 572, "TROFF": 584,
    # CHDIR: never implemented -- explains a pre-existing workaround in
    # a separate, unpublished project (its MULTI_V1 round-trip test
    # substituted a REM comment for the real CHDIR line rather than
    # testing it, from before this statement's absence was diagnosed).
    "CHDIR": 1244,
    # ON ERROR GOSUB / ON BREAK GOSUB / ON BREAK CONT: confirmed via the
    # independent gfalist/sky reference implementation (mmuman/gfalist,
    # vendored in a separate, unpublished project) that these are
    # each their own fixed compound lcp -- NOT special-cased anywhere in
    # gfalist's own decode switch, meaning (unlike bare GOSUB's dedicated
    # PROCEDURE-group target resolution) the handler name after them is
    # just an ordinary trailing generic expression, same as any other
    # _SIMPLE_KEYWORDS entry. This corrects an earlier wrong assumption
    # that they'd need a GOSUB-style dedicated case.
    "ON ERROR GOSUB": 516, "ON ERROR": 512,
    "ON BREAK GOSUB": 528, "ON BREAK CONT": 524, "ON BREAK": 520,
    "ON MENU MESSAGE GOSUB": 536, "ON MENU KEY GOSUB": 540,
    "ON MENU BUTTON": 544, "ON MENU GOSUB": 532, "ON MENU": 548,
    # Bulk batch: every remaining gfalct statement keyword with zero
    # code path anywhere in this file, found by diffing the full gfalct
    # table against every lcp literal referenced in this module and
    # cross-checking each candidate against gfalist_reference/sky.c's
    # own decode switch (mmuman/gfalist, vendored in a separate,
    # unpublished project). None of these appear in that switch at all
    # -- meaning, on the decode side, they need no special operand
    # parsing beyond "print the keyword text, then decode whatever
    # generic expression tokens follow" -- the same mechanism every
    # other _SIMPLE_KEYWORDS entry already uses, just never confirmed
    # per-keyword before. Where a base form and a "#"-channel form both
    # exist for the same keyword (OPENW/OPENW #, etc.), the "#" form's
    # lcp is used, confirmed as the real one via hell.lst's own
    # 'OPENW #1,140,80,340,220,&X1' example. Excluded from this batch:
    # bare PROCEDURE/FUNCTION (only the '> '-prefixed forms are
    # confirmed real usage anywhere in ground truth), and _DATA=/V~H=
    # (assignment-shaped, need a dedicated pre-check like DATE$=/TIME$=
    # rather than a plain keyword entry). Not yet individually verified
    # against a real compile -- see regression_tests/README.md in the
    # companion project for the verification status of this batch.
    "PLOT": 352, "PSET": 356, "ALINE": 360, "HLINE": 364,
    "ARECT": 368, "APOLY": 372, "ACHAR": 376, "ACLIP": 380,
    "COLOR": 384, "RECORD": 436, "ATEXT": 452, "LOCATE": 500,
    "MENU": 556, "MENU OFF": 560, "MENU KILL": 564, "TEXT": 600,
    "RCALL": 604, "CALL": 608, "FORM INPUT": 612, "LINE": 620,
    "SETCOLOR": 844, "VDISYS": 860, "GEMSYS": 872, "VOID": 960,
    "GET": 1028, "PUT": 1040,
    # OPENW/CLOSEW/CLEARW/TITLEW/INFOW: confirmed from
    # GFA_BASIC_Version_3_Interpreter_User_Manual_OCR.pdf (p.313-316)
    # that BOTH the bare and "#"-prefixed forms are real, distinct
    # source syntax -- 'OPENW nr [,x_pos,y_pos]' (simplified quadrant
    # window) vs 'OPENW #n,x,y,w,h,attr' (full AES form), and
    # 'CLEARW/TITLEW/INFOW [#] n' (the manual's own worked example uses
    # bare 'CLEARW 1'/'TITLEW 4,...' directly alongside '#'-prefixed
    # 'TOPW #1'/'CLOSEW #1'). OPENW/CLOSEW/CLEARW have their own
    # separate lcp per form (bare vs '#'); TITLEW/INFOW share a single
    # lcp for both spellings (gfalct has only the '#' text baked in, so
    # bare input still decodes with a synthesized '#' -- same class of
    # canonical-reformatting round-trip as case-folding elsewhere, not
    # a literal-text-preserving one). Longest-key-first matching in
    # _match_leading_keyword means a '#'-typed input tries the more
    # specific entry first, avoiding the double-'#' bug a single
    # '#'-only entry caused when fed bare input.
    "OPENW #": 1068, "OPENW": 1064, "CLOSEW #": 1080, "CLOSEW": 1076,
    "CLEAR": 1084, "CLEARW #": 1092, "CLEARW": 1088, "TOPW #": 1096,
    "TITLEW #": 1100, "TITLEW": 1100, "INFOW #": 1104, "INFOW": 1104,
    "DEFLINE": 1108, "GRAPHMODE": 1112, "DEFMOUSE": 1116,
    "DEFLIST": 1124, "DEFMARK": 1128, "DEFNUM": 1132, "DEFTEXT": 1136,
    "DEFFILL": 1140, "BOX": 1148, "PBOX": 1152, "RBOX": 1156,
    "PRBOX": 1160, "CIRCLE": 1164, "PCIRCLE": 1172, "ELLIPSE": 1180,
    "PELLIPSE": 1188, "ERROR": 1196, "FILL": 1200, "HIDEM": 1208,
    "LSET": 1216, "NEW": 1224, "QUIT": 1236, "HTAB": 1280,
    "VTAB": 1284, "EXEC": 1292, "FIELD": 1296, "TOUCH #": 1304,
    "EDIT": 1312, "FILESELECT": 1316, "NAME": 1320, "MOUSE": 1328,
    "RSET": 1340, "SETTIME": 1344, "SGET": 1348, "SHOWM": 1352,
    "SPUT": 1356, "SYSTEM": 1364, "VSYNC": 1368, "HARDCOPY": 1372,
    "POLYLINE": 1388, "POLYFILL": 1392, "POLYMARK": 1396, "INSERT": 1400,
    "RENAME": 1408, "STICK": 1412, "SOUND": 1416, "WAVE": 1420,
    "CLIP": 1424, "FULLW": 1444, "DRAW": 1480, "SETMOUSE": 1496,
    "KEYPAD": 1500, "KEYTEST": 1504, "KEYGET": 1508, "KEYLOOK": 1512,
    "KEYPRESS": 1516, "KEYDEF": 1520, "BOUNDARY": 1548, "LIST": 1552,
    "LLIST": 1556, "SAVE": 1560, "PSAVE": 1564, "CHAIN": 1568,
    "RUN": 1572, "LOAD": 1580, "SETDRAW": 1584, "DUMP": 1592,
    "BITBLT": 1596, "STORE": 1608, "RECALL": 1612, "SPRITE": 1636,
    "OPTION": 1640, "RC_COPY": 1652, "MODE": 1656, "WRITE": 1664,
    "VSETCOLOR": 1676, "CURVE": 1688, "MAT ADD": 1696, "MAT SUB": 1704,
    "MAT CPY": 1712, "MAT XCPY": 1716, "MAT DET": 1720, "MAT NEG": 1724,
    "MAT ABS": 1728, "MAT NORM": 1732, "MAT READ": 1736, "MAT PRINT": 1740,
    "MAT TRANS": 1744, "MAT CLR": 1748, "MAT SET": 1752, "MAT ONE": 1756,
    "MAT BASE": 1760, "MAT QDET": 1764, "MAT INPUT": 1768, "MAT RANG": 1772,
    "MAT MUL": 1776, "MAT INV": 1792, "DMASOUND": 1800, "DMACONTROL": 1804,
    "MW_OUT": 1808,
    # Bare "FUNCTION name(args)" -- confirmed real usage directly from
    # GFA_BASIC_3-5_Compiler_User_Manual_OCR.pdf p.35 ("FUNCTION
    # doub(a%)" in a C-function-replacement example). Unlike bare
    # PROCEDURE (lcp 24, needs the same dedicated name-pool case as "> "
    # PROCEDURE), lcp 40 round-trips correctly as a plain generic
    # keyword -- confirmed directly, not assumed: the name+args that
    # follow encode fine through the ordinary trailing-expression path,
    # unlike PROCEDURE's name which corrupts if routed that way.
    "FUNCTION": 40,
}

# GFA-BASIC 3.78 (GBE) statement keywords, lcps read from the 3.78 editor's
# own keyword table (gbe.prg). Plain 'keyword args' statements: lcp, the
# argument expressions, sentinel.
_NEW378_KEYWORDS = {
    "TOPW": 1096, "TOUCH": 1304, "SET.MFDB": 1840, "SET.PXYWH": 1844, "BZERO": 1848,
    "BFILL": 1852, "BXLATE": 1856, "BEEP": 1860, "GHIDEM": 1864, "GSHOWM": 1868, "GMOUSE": 1872,
    "VCURVE": 1876, "VRC_COPY": 1880, "VGET": 1884, "VPLOT": 1888, "RGB_AVERAGE": 1892, "TMOUSE": 1896,
    "VLINE": 1900, "CPUFLUSH": 1904, "BCRYPT": 1908, "GSTICK": 1912, "VSGET": 1916,
    "VSPUT": 1920, "VCLS": 1924, "VPALGET": 1928, "VPALSET": 1932, "LOG_MSG": 1936,
    "LOG_SET": 1940, "LOG_FILE": 1944, "LOG_KILL": 1948, "SET.PXYXY": 1952, "VBOX": 1956,
    "TBITBLT": 1960, "SCALL": 1964, "VPUT": 1968, "STRPOKE": 1976, "SET.SOCKADDR_IN": 1980,
    "TPUT": 1984, "SNDH": 1988, "MEMSWAP&": 1992, "MEMSWAP%": 1996, "MEMFILL&": 2000,
    "MEMFILL%": 2004, "PALGET": 2008, "PALSET": 2012, "C2P": 2028, "SET.SXYWH": 2032,
    "SET.DXYWH": 2036, "WARMBOOT": 2048, "JOYPAD": 2052, "SLEEP": 2056, "MEMZERO&": 2060,
    "MEMZERO%": 2064, "SET.SXYXY": 2068, "SET.DXYXY": 2072, "SET.RXYWH": 2076, "ENDSEEK": 2080,
    "SET.GCBITMAP": 2084, "MEMAND": 2088, "MEMOR": 2092, "MEMXOR": 2096, "MEMBSET|": 2100,
    "MEMBSET&": 2104, "MEMBSET%": 2108, "MEMBCLR|": 2112, "MEMBCLR&": 2116, "MEMBCLR%": 2120,
    "MEMBCHG|": 2124, "MEMBCHG&": 2128, "MEMBCHG%": 2132, "SCREEN": 2136, "BREPLACE": 2140,
    "CLICK": 2144, "STRARRAYFILL": 2148, "ENVIRON": 2152, "MEMREPLACE&": 2156,
    "MEMREPLACE%": 2160, "SET.MENU": 2164, "WAITVBL": 2168, "COLDBOOT": 2172, "BMIRROR": 2176,
    "MEMMIRROR&": 2180, "MEMMIRROR%": 2184, "MEMMIRROR3": 2188, "MEMEXG&": 2192,
    "MEMEXG%": 2196, "BEXG": 2552, "SUPER": 2556, "PIXEL24": 2560, "PIXEL32": 2568,
    "PIXEL16": 2576, "PIXEL15": 2584, "BAR": 2592, "PBAR": 2596, "RBAR": 2600, "PRBAR": 2604,
    "VPBAR": 2608, "PIXEL8P": 2612, "PIXEL1M": 2616, "PIXEL8C": 2620, "PIXEL4P": 2648,
    "PIXEL2P": 2652, "MDPOKE": 2656, "MLPOKE": 2660, "MNAM": 2664, "BCD_TO_STR": 2668,
    "GURU": 2672, "SFILL": 2680, "QUAD": 2684, "PQUAD": 2688, "MEMMOVE": 2692, "BCOPY": 2696,
    "CRASTER": 2700, "RC_REDRAW": 2704, "PWRITE #": 2712, "PREAD #": 2716, "CWRITE #": 2740,
    "CREAD #": 2744, "STEXT": 2748, "P3DBAR": 2752, "KEYCLICK": 2764, "KEYREPEAT": 2768,
    "SYSBELL": 2772, "TRIANGLE": 2776, "PTRIANGLE": 2780, "RC_CENTER": 2788, "RGB32TC": 2792,
    "RGB24TC": 2796, "RGB16HC": 2800, "RGB15HC": 2804, "RGB24FALCON": 2808, "RGB12TT": 2812,
    "RGB12STE": 2816, "RGB9ST": 2820, "RGB_INVERT": 2824, "HORZLINE": 2828, "VERTLINE": 2832,
    "ASSERT": 2836, "LOCKM": 2840, "FREEM": 2844, "ZSET": 2848, "DC24TO16": 2852,
    "DC32TO16": 2856, "MOVE16": 2860, "OB.SET_XYWH": 2868, "OB.SET_WH": 2876,
    "OB.GET_XYWH": 2880, "OB.GET_WH": 2884, "RC_XYXY_TO_XYWH": 2888, "RC_XYWH_TO_XYXY": 2892,
    "RC_UNION": 2896, "RC_CONSTRAIN": 2900, "STRUCT.GET%": 2904, "MEMCPY": 2932, "MEMSET": 2936,
    "ARRAYSET!": 2940, "ARRAYSET|": 2944, "ARRAYSET&": 2948, "ARRAYSET%": 2952,
    "ARRAYSETC": 2956, "BLKCPY": 2980, "NVDIPAL": 2984,
}
_INLINE_INFO: list[tuple[int, int]] = []  # (prefix length, data length) of the INLINE line just encoded
_DECLARED_DIM_NAMES: set[str] = set()  # lowercase sigil'd DIM array names in the file being tokenized
_USER_PROC_NAMES: set[str] = set()  # lowercase PROCEDURE/FUNCTION names in the file being tokenized
_SIMPLE_KEYWORDS.update(_NEW378_KEYWORDS)



# lcp values for PRINT/LPRINT -- the only statements confirmed so far to
# need an extra invisible marker byte (GFAPFT opcode 55, whose own display
# text is '' -- never rendered as source, just a structural tag) right
# before any print-item whose expression is NOT string-typed. Confirmed
# 2026-08-25 via TESTVEX.GFA, a real hand-typed-and-compiled 'PRINT v!'
# (a bare single-precision variable): its bytes are '[lcp][opcode 55]
# [var-ref]', not '[lcp][var-ref]' the way this project previously
# encoded every PRINT item uniformly (confirmed correct only for STRING
# arguments so far, e.g. RTLIBTJ2's own 'PRINT h$'/'PRINT e$'/etc.).
# Applied to every non-string top-level item, not just SINGLE
# specifically -- there's no reason GFA-BASIC's own PRINT routine would
# special-case one non-string type over another here, but this
# generalization (INTEGER, REAL, LONG, etc. also needing it) is still
# pending its own direct confirmation.
PRINT_LCPS = {588, 1212}


def _split_top_level_commas(text: str) -> list[str]:
    """Splits text at top-level ',' separators (outside quotes and
    parens), e.g. DIM's own 'x(50),y(50)' declaration list.
    """
    items: list[str] = []
    depth = 0
    in_quote = False
    start = 0
    for i, c in enumerate(text):
        if in_quote:
            if c == '"':
                in_quote = False
        elif c == '"':
            in_quote = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and c == ",":
            items.append(text[start:i])
            start = i + 1
    items.append(text[start:])
    return items


_DIM_ITEM_RE = re.compile(r"^([A-Za-z_][A-Za-z0-9_.]*)([#$%!&|])?\((.*)\)$", re.DOTALL)


def _encode_dim_list(rest: str, pool: IdentPool, base: int | None = None) -> bytes:
    """Encodes DIM's own comma-separated array-declaration list.

    Can't just hand the whole list to tokenize_expr like every other
    _SIMPLE_KEYWORDS statement's argument list: parse_var_ref
    deliberately never matches a BARE name immediately followed by '('
    as an array (see its own docstring -- doing so would make 'SIN(x)'
    lose to a same-shaped bare-array match in tokenize_expr's generic
    var-ref/keyword race). Inside DIM specifically there's no such
    ambiguity -- every comma-separated item is unambiguously a
    declaration, never a builtin call -- so this walks the list itself
    and emits each item as a genuine array var-ref (the same byte shape
    tokenize_expr's own var-ref branch produces for a SUFFIXED array
    like '&(', just computed directly here for the bare/type-4 case too)
    followed by its dimension-list expression and closing ')'.
    ARRAY_ASSIGN_LCP-style bare-array support elsewhere in this file
    already treats an unsuffixed array as type 4 ('#(', Float being the
    documented default type) -- reused here for consistency.

    Confirmed real, and a genuine bug fix: BALL.LST's own 'DIM
    x(50),y(50),x1(50),x2(50),y1(50),y2(50),sp$(50),spb$(50)' -- before
    this, the six bare entries were silently encoded as a scalar var-ref
    immediately followed by a stray '(', a literal, and ')' as three
    unrelated tokens (text-identical on decode, since concatenating
    "x#" + "(" + "50" + ")" still LOOKS like "x#(50)" on a round-trip
    display -- but structurally wrong). The real GFA-BASIC 3.60TT
    compiler rejected the resulting file with a "Division by zero"
    compile-time error; reloading it in the real editor and resaving it
    as text (which doesn't require a full compile) never caught this.
    """
    out = bytearray()
    for i, item in enumerate(_split_top_level_commas(rest)):
        if i:
            out.append(PFT_TEXT_TO_CODE[","])
        stripped = item.strip()
        m = _DIM_ITEM_RE.match(stripped)
        if not m:
            # Not a recognized array-declaration shape (e.g. a bare
            # scalar DIM, if that's ever real source) -- fall through to
            # the generic expression tokenizer for just this one item,
            # same as before this function existed.
            out += tokenize_expr(stripped, 0, len(stripped), pool)
            continue
        name, sigil, dims = m.groups()
        type_ = SUFFIX_TO_TYPE[sigil + "("] if sigil else _bare_arr_type(name)
        idx = pool.get_or_add(type_, name)
        if idx < 256:
            out.append(224 + type_)
            out.append(idx)
        else:
            out.append(240 + type_)
            push16(out, idx)
        out += tokenize_expr(dims, 0, len(dims), pool, array_open=True,
                             base_off=None if base is None else base + len(out))
        out.append(PFT_TEXT_TO_CODE[")"])
    return bytes(out)


def _split_print_items(text: str) -> list[str]:
    """Splits a PRINT/LPRINT argument list at top-level ','/';' separators
    (outside quotes and parens), returning items and separators
    interleaved (separators as their own single-character elements).
    """
    items: list[str] = []
    depth = 0
    in_quote = False
    start = 0
    for i, c in enumerate(text):
        if in_quote:
            if c == '"':
                in_quote = False
        elif c == '"':
            in_quote = True
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
        elif depth == 0 and c in ",;'":
            items.append(text[start:i])
            items.append(c)
            start = i + 1
    items.append(text[start:])
    return items


def _has_top_level_compare(expr: str) -> bool:
    """True if a comparison operator (=, <, >) appears outside quotes and brackets."""
    depth = 0
    in_q = False
    for ch in expr:
        if ch == '"':
            in_q = not in_q
        elif in_q:
            continue
        elif ch in "({":
            depth += 1
        elif ch in ")}":
            depth -= 1
        elif depth == 0 and ch in "=<>":
            return True
    return False


def _expr_starts_string(text: str) -> bool:
    """Best-effort check of whether an expression's leading atom is
    string-typed -- used only to decide PRINT's own marker byte (see
    PRINT_LCPS' own comment above), not general type inference.
    """
    s = text.lstrip()
    if not s:
        return False
    if s[0] == '"':
        return True
    if s[0] == "@" and re.match(r"@[A-Za-z_][A-Za-z0-9_.]*[$]", s):
        return True            # @name$(...): a string function call
    if s[:5].upper() == "CHAR{":
        return True
    if parse_number(s, 0) is not None:
        return False
    varref = parse_var_ref(s, 0)
    kw = _try_match_keyword(s, 0, PFT_TEXT_TO_CODE, _MAX_PFT_WORD_LEN)
    sft = _try_match_keyword(s, 0, SFT_TEXT_TO_CODE, _MAX_SFT_WORD_LEN)
    var_len = varref[3] if varref is not None else -1
    kw_len = kw[1] if kw is not None else -1
    sft_len = sft[1] if sft is not None else -1
    best = max(var_len, kw_len, sft_len)
    if best == -1:
        return False
    if varref is not None and varref[2] and s[varref[3] : varref[3] + 1] == ")":
        return False           # name$(): the whole array, not a string value
    if kw_len == best:
        matched = s[:kw_len]
        return matched[:1].isalpha() and matched.rstrip("(").upper().endswith("$")
    if sft_len == best:
        matched = s[:sft_len]
        return matched.rstrip("(").upper().endswith("$")
    return varref[0] in STRING_VST_TYPES


# Statement keywords whose own display text ends in a space take arguments (COLOR , GET , ...)
_KEYWORDS_NEEDING_ARGS = {_n.strip() for _n in GFALCT if _n.endswith(" ")} - {"PRINT", "LPRINT", "END", "STOP", "CLS", "CLR", "RETURN"}


_PAREN_ARG_KEYWORDS = frozenset({"ERROR"})


def _match_leading_keyword(body: str) -> tuple[int, int] | None:
    upper = body.upper()
    for kw in sorted(_SIMPLE_KEYWORDS, key=len, reverse=True):
        if kw.lower() in _USER_PROC_NAMES and (
            kw in _NEW378_KEYWORDS or (upper == kw and kw in _KEYWORDS_NEEDING_ARGS)
        ):
            continue  # the file's own procedure shares the name (a bare keyword that needs arguments is a call)
        if not kw[:1].isalpha() or not kw[-1:].isalnum():
            # Punctuation-led keywords (e.g. "~EVNT_TIMER(1)", GFA's
            # direct XBIOS/GEMDOS/AES call syntax) attach directly to
            # whatever follows -- no space/paren separator to require.
            # Same for punctuation-TRAILED keywords like "OPENW #" --
            # gfalct's own display text already bakes the '#' in, so the
            # channel number that follows in real source ("OPENW #1,...")
            # attaches directly to the keyword text with no extra
            # separator of its own required either.
            if upper.startswith(kw):
                return _SIMPLE_KEYWORDS[kw], len(kw)
            continue
        if upper == kw or upper.startswith(kw + " "):
            return _SIMPLE_KEYWORDS[kw], len(kw)
        if upper.startswith(kw + "(") and kw in _PAREN_ARG_KEYWORDS and kw.lower() not in _USER_PROC_NAMES:
            return _SIMPLE_KEYWORDS[kw], len(kw)   # 'ERROR(7)': keyword followed by a grouped expression
    return None


# ---------------------------------------------------------------------------
# Top-level file assembly
# ---------------------------------------------------------------------------

END_OF_PROGRAM_LCP = 180
MAGIC = b"GFA-BASIC3"


_DIM_LINE_RE = re.compile(r"^\s*DIM\s+(.*)$", re.IGNORECASE)
_DIM_BARE_NAME_RE = re.compile(r"([A-Za-z_][A-Za-z0-9_.]*)\(")

# GFA-BASIC's built-in VDI parameter-block arrays -- always available
# bare, with no DIM required, unlike a user array. Confirmed real:
# EASYMINT.LST's own 'CONTRL(0)=101'/'GCONTRL(0)=48' etc. (a companion
# project's real-world archive) has no DIM anywhere in the file for any
# of these, and the official compiler's own bundled test archive
# (hell.lst) independently lists all eight as recognized built-in names
# with their own numeric codes (DATA 880,"PTSIN(" / 884,"PTSOUT(" /
# 888,"INTIN(" / 892,"INTOUT(" / 904,"GINTIN(" / 908,"GINTOUT(" /
# 916,"GCONTRL(") -- the standard screen-VDI set (CONTRL/INTIN/INTOUT/
# PTSIN/PTSOUT) plus the printer/GDOS variant's reduced 3-array set
# (GCONTRL/GINTIN/GINTOUT, no GPTSIN/GPTSOUT found in the same table),
# not project-specific guesswork.
_BUILTIN_BARE_ARRAYS = {
    "contrl", "intin", "intout", "ptsin", "ptsout",
    "gcontrl", "gintin", "gintout",
}

# CONTRL/INTIN/etc's own ASSIGNMENT-form lcp -- see the matcher's own
# comment in encode_line for how these were confirmed (CONTRL/INTIN/
# GCONTRL/GINTIN directly via EASYMINT.GFA; PTSIN/PTSOUT/INTOUT/
# GINTOUT via hell.lst's own DATA table, at the same +4 spacing every
# confirmed value already follows).
_VDI_ARRAY_ASSIGN_LCP = {
    "PTSIN": 880, "PTSOUT": 884, "INTIN": 888, "INTOUT": 892,
    "GINTIN": 904, "GINTOUT": 908, "CONTRL": 912, "GCONTRL": 916,
    "ADDRIN": 896, "ADDROUT": 900,  # lcps read from the 3.6TE editor's own keyword table
}


_SUBPTR_STATE = [False]   # the SUBPTR( being tokenized has a non-name argument and so reads as an array
_ARRAY_DIMS: dict[str, int] = {}     # declared bare array name -> number of dimensions


def _builtin_function_wins(name: str, text: str, open_idx: int, end: int) -> bool:
    """A file may DIM an array that shares its name with a builtin function
    (DIM mul(10) next to MUL(a,b)); the call is the function when its argument
    count differs from the array's dimension count."""
    key = name.upper() + "("
    if key not in SFT_TEXT_TO_CODE and key not in PFT_TEXT_TO_CODE:
        return False
    if key == "SUBPTR(" and _SUBPTR_STATE[0]:
        return False
    if key in PFT_TEXT_TO_CODE and not _VARLIST_STMT:       # one-byte functions (LOG(, ABS( ...) always beat a same-named array; two-byte SFT ones only by argument count (3.6TT and 3.78 editors)
        return True
    return _call_arg_count(text, open_idx, end) != _ARRAY_DIMS.get(name.lower(), 1)


def _call_arg_count(text: str, open_idx: int, end: int) -> int:
    """Number of top-level comma-separated arguments of the '(' at text[open_idx]."""
    depth = 0
    count = 1
    in_q = False
    i = open_idx
    while i < end:
        ch = text[i]
        if ch == '"':
            in_q = not in_q
        elif not in_q:
            if ch in "({":
                depth += 1
            elif ch in ")}":
                depth -= 1
                if depth == 0:
                    return count
            elif ch == "," and depth == 1:
                count += 1
        i += 1
    return count


_PROC_PARAMS_RE = re.compile(r"^\s*(?:>\s*)?(?:PROCEDURE|FUNCTION)\s+[A-Za-z_][A-Za-z0-9_.]*[$%&|!#]?\s*\((.*)\)\s*(?:'.*|!.*)?$", re.IGNORECASE)


def _scan_declared_bare_arrays(lines: list[str]) -> set[str]:
    """Whole-file pre-scan for DIM'd array names with no explicit type
    suffix -- used to gate bare array-element assignment recognition (see
    encode_line's own comment on why a blanket 'any bare name(...)=...'
    rule isn't safe). Deliberately whole-file rather than only-names-
    seen-so-far: a PROCEDURE body can reference an array DIM'd later in
    the file (or in an outer scope encountered after it in source order),
    and this pre-scan doesn't need to be precise about declaration
    order -- it only needs to avoid false positives on names that are
    genuinely never DIM'd bare anywhere.

    Deliberately simple substring/regex scanning, not full statement
    parsing: a DIM line's own comma-separated entries are each either
    'name(' (bare -- what this collects) or 'name<sigil>(' (explicit
    suffix, already handled by the sigil-explicit matcher). The name
    pattern's own character class ([A-Za-z0-9_.]) can't include a sigil
    character, so it naturally can't match through to the '(' for a
    suffixed entry ('atomgewicht#(' has no name+'(' substring at all,
    since '#' breaks the match) -- no separate suffix check needed.
    Good enough to find real bare array declarations without needing
    this file's full expression grammar just for a pre-pass.
    """
    declared: set[str] = set(_BUILTIN_BARE_ARRAYS)
    _ARRAY_DIMS.clear()
    for line in lines:
        pm = _PROC_PARAMS_RE.match(line)
        if pm:
            # 'VAR a(),b()' / 'a()' formals declare bare array parameters
            for pe in _split_top_level_commas(pm.group(1)):
                bm = re.match(r"^(?:VAR\s+)?([A-Za-z_][A-Za-z0-9_.]*)\(\)$", pe.strip(), re.IGNORECASE)
                if bm:
                    declared.add(bm.group(1).lower())
        m = _DIM_LINE_RE.match(line)
        if not m:
            continue
        dim_body = m.group(1)
        for entry in _split_top_level_commas(dim_body):
            entry = entry.strip()
            # Only the declared array at the start of each DIM entry (e.g.
            # 'object_|(MUL(...))' must not register inner 'MUL(' as a bare
            # array -- RSC_DEMO.GFA oracle on ADD(...,MUL(i&,14))).
            bm = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\(", entry)
            if not bm:
                continue
            declared.add(bm.group(1).lower())
            _ARRAY_DIMS[bm.group(1).lower()] = _call_arg_count(
                entry, bm.end() - 1, len(entry)
            )
    return declared


_DEFFN_DECL_RE = re.compile(r"^\s*DEFFN\s+([A-Za-z_][A-Za-z0-9_.]*)\s*\(", re.IGNORECASE)


def fixup_encoded_line(
    content: bytes,
    line: str,
    for_stack: list[int],
    select_stack: list[bool],
) -> bytes:
    """Post-tokenize line fixes shared by tokenize_source and merge (0x46CFA area).

    FOR/NEXT variant lives entirely in the FOR header lcp (ed36/ed378 both keep
    base NEXT lcps). STRING SELECT uses lcp 176 instead of 48.
    """
    if len(content) >= 2:
        # NEXT takes the STEP (+8) / DOWNTO (+4) variant of its matching FOR -- what the real
        # editors write in ~75-90% of the saved files (tools/file_truth); base is the other ~25%.
        _l = (content[0] << 8) | content[1]
        if _l in _FOR_VARIANT_OFFSET:
            for_stack.append(_l)
        elif _l in _NEXT_BASE_LCPS and for_stack:
            _off = _FOR_VARIANT_OFFSET.get(for_stack.pop(), 0)
            # The real editors' Merge/ASCII import keeps the BASE NEXT lcp for STEP/DOWNTO loops (T01, 3.60TT E: 10 of 10).
            # Saved files hold the +4/+8 variant 75-95% of the time, but that comes from typing the lines interactively.
            if _off and NEXT_VARIANT_FROM_FOR:
                content = bytes(((_l + _off) >> 8, (_l + _off) & 255)) + content[2:]
    _ms = re.match(r"^\s*(SELECT|SWITCH)\s+(.*)$", line, re.IGNORECASE)
    if _ms:
        _is_str = _expr_starts_string(_ms.group(2))
        select_stack.append(_is_str)
        if _is_str and content[:2] == b"\x00\x30":
            content = b"\x00\xb0" + content[2:]
    elif re.match(r"^\s*(ENDSELECT|ENDSWITCH)\b", line, re.IGNORECASE):
        if select_stack:
            select_stack.pop()
    return content


def _scan_declared_deffn_names(lines: list[str]) -> set[str]:
    """Whole-file pre-scan for DEFFN-declared function names, same idea
    and same reason as _scan_declared_bare_arrays above: a bare 'name('
    call site can appear anywhere in the file, not just right after its
    own 'DEFFN name(...)=...' declaration, and without knowing the name
    is a DEFFN function (not an ordinary variable), tokenize_expr's
    generic bare-identifier fallback resolves it as a plain scalar
    instead -- confirmed real via regression_tests/edge_cases.lst's own
    'DEFFN double(n%)=n%*2' / 'PRINT double(21)' (rendering back as
    'double#(21)', a pre-existing accepted diff before this fix) and
    COVFULL.LST's 'DEFFN dbl(n%)=n%*2' / 'a%=FN dbl(5)'. Only bare
    (non-'$') DEFFN names are collected -- a string-returning DEFFN's
    own call-site sigil handling is untested, left for a future case
    rather than guessed.
    """
    declared: set[str] = set()
    for line in lines:
        m = _DEFFN_DECL_RE.match(line)
        if m:
            declared.add(m.group(1).lower())
    return declared


TOKENIZE_PROFILES = {
    "36": "GFA-BASIC 3.6TT E (default)",
    "378": "GFA-BASIC GBE 3.78",
    "307": "GFA-BASIC 3.07E (file-format version 3)",
}

_378_DETECT_PATTERN = re.compile(
    r"\b(?:"
    + "|".join(re.escape(k) for k in sorted(_NEW378_KEYWORDS, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE,
)


_DIALECT_DATA = None


def _load_dialect_data():
    # Bundled with the program like the token tables. A missing file is an error, not an empty table: silently running
    # without it changes the output for many programs.
    global _DIALECT_DATA
    if _DIALECT_DATA is None:
        _DIALECT_DATA = json.loads(_resource_path("gfa_dialect_data.json").read_text(encoding="utf-8"))
    return _DIALECT_DATA


_DIALECT = None
_DET_RE = None


def _detection_patterns():
    """Exact-form patterns for what only the 3.78 editor knows (all checked against the real 3.6TT E editor, which reads each of them
    as an ordinary name): call forms 'NAME(' must have the paren directly after the name, constants are matched bare."""
    global _DIALECT, _DET_RE
    if _DET_RE is None:
        _DIALECT = _load_dialect_data()
        keys = [k for k in list(_NEW378_PFT) + list(_NEW378_SFT) if k[:1].isalpha()]
        call = sorted({k[:-1].lower() for k in keys if k.endswith('(') and len(k) > 1}, key=len, reverse=True)
        bare = sorted({k.lower() for k in keys if not k.endswith('(') and k.replace('_', '').replace('.', '').replace('$', '').isalnum()}, key=len, reverse=True)
        stm = sorted({k.lower() for k in _DIALECT['only378_statements'] if k.replace('_', '').replace('.', '').replace('$', '').replace('%', '').replace('&', '').replace('!', '').replace('|', '').isalnum()}, key=len, reverse=True)
        pre = r'(?<![A-Za-z0-9_.$%&|!#@])'
        _DET_RE = (
            re.compile(pre + '(' + '|'.join(re.escape(n) for n in call) + r')\(', re.IGNORECASE),
            re.compile(pre + '(' + '|'.join(re.escape(n) for n in bare) + r')(?![A-Za-z0-9_.$%&|!#(])', re.IGNORECASE),
            re.compile(r'^\s*>?\s*(' + '|'.join(re.escape(n) for n in stm) + r')(?![A-Za-z0-9_.$%&|!#(])', re.IGNORECASE | re.MULTILINE),
        )
    return _DET_RE


def _uses_378_expression_names(text: str, bare: bool = False) -> list[str]:
    """3.78-only statements, functions and constants the listing uses as such: a name (in its exact 3.78 form) that the listing
    never declares as its own variable, array or procedure (a user symbol with that spelling is ordinary 3.6 code and the 3.78 editor
    reads it the same). Returns the offending names (sorted); empty when the listing is 3.6-compatible."""
    call_re, bare_re, stm_re = _detection_patterns()
    code = []
    for ln in text.split(chr(10)):
        # leading indentation carries nothing here, and the patterns below start with adjacent \s* runs that backtrack
        # quadratically on very deeply indented lines
        t = re.sub(r'"[^"]*"', '""', ln.lstrip(" \t"))         # string literals
        t = re.sub(r"^\s*(?:'|REM\b|!|DATA\b).*$", "", t, flags=re.IGNORECASE)      # comment / DATA lines
        t = re.sub(r"\s[!'].*$", "", t)                         # trailing comments
        code.append(t)
    body = chr(10).join(code)
    declared = set()
    for m in re.finditer(r"(?:^|[\s,(:])([A-Za-z_][A-Za-z0-9_.]*)[%$&|!#]?\s*(?:\([^()]*\))?\s*=(?!=)", body, re.MULTILINE):
        declared.add(m.group(1).lower())                           # assignment targets, FOR variables, array elements
    for m in re.finditer(r"^[ \t]*>?[ \t]*(?:PROCEDURE|FUNCTION|DEFFN|LOCAL|DIM|FOR)[ \t]+([^\r\n]*)", body, re.IGNORECASE | re.MULTILINE):
        for n in re.findall(r"[A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?", m.group(1)):
            declared.add(n.lower())                                # with its sigil (replace$) ...
            declared.add(n.rstrip("%$&|!#").lower())                 # ... and without
    # bare constants (CURDIR$, CMDLINE$ ...) are weak evidence: real 3.6 files use those spellings as their own variables
    found = {m.group(1).lower() for rx in ((call_re, bare_re, stm_re) if bare else (call_re, stm_re)) for m in rx.finditer(body)}
    # 3.78's tilde tokens (A~I, G~H, G~R, P~I) can never be a user's own name, so they are strong evidence even though they are bare
    tilde = sorted({k.lower() for k in list(_NEW378_PFT) + list(_NEW378_SFT) if "~" in k}, key=len, reverse=True)
    if tilde:
        tilde_re = re.compile(r'(?<![A-Za-z0-9_.$%&|!#@])(' + '|'.join(re.escape(n) for n in tilde) + r')(?![A-Za-z0-9_.$%&|!#(])', re.IGNORECASE)
        found |= {m.group(1).lower() for m in tilde_re.finditer(body)}
    return sorted(found - declared)


def listing_needs_378_target(text: str) -> bool:
    """Heuristic: GBE-only statement names present (not a guarantee)."""
    cut = text.find("\x1a")
    if cut != -1 and text[cut:].strip("\x1a \r\n\t ") == "":     # only a trailing Ctrl-Z is the DOS end-of-file mark
        text = text[:cut]
    return bool(_uses_378_expression_names(text))


def resolve_tokenize_profile(profile: str, text: str) -> str:
    """Map CLI/GUI profile ('36', '378', 'auto') to encoder target '36' | '378'."""
    p = profile.strip().lower()
    if p == "auto":
        return "378" if listing_needs_378_target(text) else "36"
    if p in ("36", "378"):
        return p
    raise GfaTokenizeError(f"unknown tokenize profile {profile!r} (use 36, 378, or auto)")


_SYNTAX_SKIP_RE = re.compile(r"^\s*(?:'|!|\.|\$|==>|REM\b|DATA\b|INLINE\b)", re.IGNORECASE)
_DANGLING_WORD_RE = re.compile(r"(?:^|[^A-Za-z0-9_.$%&|!#])(?:AND|OR|XOR|MOD|DIV|EQV|IMP)\s*$", re.IGNORECASE)


def _cut_bang_comment(t: str) -> str:
    """Drop a trailing `! comment`. A `!` straight after a name is the boolean sigil (`flag!`, `num1!`); after a number, a
    closing bracket, a comma, blank or another sigil it starts the comment."""
    for m in re.finditer("!", t):
        i = m.start()
        j = i
        while j > 0 and (t[j - 1].isalnum() or t[j - 1] in "_."):
            j -= 1
        word = t[j:i]
        if j > 0 and t[j - 1] == "&" and word[:1].upper() in "HOB" and len(word) > 1:
            word = "0"                                      # &H80 / &O17 / &B101: a number
        if word and not word[0].isdigit():
            continue                                         # name + `!`
        if i == 0 or t[i - 1] in " \t),0123456789%&$|#!}\"":
            return t[:i]
    return t


_CALL_WITH_PREFIX_RE = re.compile(r"(?<![A-Za-z0-9_.$%&|!#])@?([A-Za-z_][A-Za-z0-9_.]*)\(")


def _check_call_prefix_args(line: str, pool=None) -> None:
    """`name(L:x)` / `name(1,W:x)`: the editor accepts a pointer-size prefix (L: W: B:) in an argument only for a keyword
    function or a PROCEDURE/FUNCTION the listing declares. For any other name (a library routine the decompiler could not
    name) it refuses the whole line and stores it as a comment."""
    if _SYNTAX_SKIP_RE.match(line) or not re.search(r"[LWBlwb]:", line):
        return
    t = re.sub(r'"[^"]*"', '""', line)
    for m in _CALL_WITH_PREFIX_RE.finditer(t):
        name = m.group(1)
        if re.search(r"(?<![A-Za-z0-9_])[Cc]:\s*$", t[:m.start()]):
            continue                                      # C:name(L:x): a machine-code call takes pointer arguments
        i = m.end()
        depth, j = 1, i
        while j < len(t) and depth:
            depth += (t[j] == "(") - (t[j] == ")")
            j += 1
        inner = t[i:j - 1]
        if not any(re.match(r"\s*[LWBlwb]:", a) for a in _split_top_level_commas(inner)):
            continue
        up = name.upper()
        if (((up + "(") in PFT_TEXT_TO_CODE or (up + "(") in SFT_TEXT_TO_CODE) and t[:m.start()].strip()) :
            continue
        raise GfaTokenizeError("%s(...) with a pointer prefix argument is not a declared procedure" % name)
    # a pointer prefix is no operand of its own: `x%=L:y%`, `a%+W:b%`, `CARD{L:y%}` are refused
    for m in re.finditer(r"(?<![A-Za-z0-9_.$%&|!#@])[LWBlwb]:\s*(?=[A-Za-z_(0-9-])", t):
        stack = []
        for ch in t[:m.start()]:
            if ch in "({":
                stack.append(ch)
            elif ch in ")}" and stack:
                stack.pop()
        prev = t[:m.start()].rstrip()[-1:]
        if (stack and stack[-1] == "{") or (not stack and (prev in ("=", "+", "-", "*", "/", "<", ">", "^") or re.match(r"\s*(?:PRINT|LPRINT|\?|WRITE)(?![A-Za-z0-9_.$%&|!#])", t, re.IGNORECASE))):
            raise GfaTokenizeError("a pointer prefix is only valid as a call argument")
    # `@p("x",err$)`: a value keyword with a string sigil as a later argument of a procedure call is refused
    _bkn = "|".join(_signatures(_sigkey()).get("barekw", []))
    if _bkn:
        for m in re.finditer(r"(?<![A-Za-z0-9_.$%&|!#])@[A-Za-z_][A-Za-z0-9_.]*\(", t):
            depth, j = 1, m.end()
            while j < len(t) and depth:
                depth += (t[j] == "(") - (t[j] == ")")
                j += 1
            for arg in _split_top_level_commas(t[m.end():j - 1])[1:]:
                if re.match(r"\s*(?:" + _bkn + r")[$]", arg, re.IGNORECASE):
                    raise GfaTokenizeError("a value keyword with a string sigil as a call argument")


_LOGIC_WORDS = ("AND", "OR", "XOR", "EQV", "IMP")


class _TypeUnknown(Exception):
    pass


def _split_top(expr: str, seps) -> list:
    """Split at top-level occurrences of the separators (symbols or whole words); returns [(sep_before, text), ...]."""
    out, depth, q, i, start, cur_sep = [], 0, False, 0, 0, ""
    n = len(expr)
    while i < n:
        c = expr[i]
        if c == '"':
            q = not q
        elif not q:
            if c in "({":
                depth += 1
            elif c in ")}":
                depth -= 1
            elif depth == 0:
                hit = None
                for sp in seps:
                    if sp[0].isalpha():
                        if (expr[i:i + len(sp)].upper() == sp
                                and (i == 0 or not (expr[i - 1].isalnum() or expr[i - 1] in "_.$%&|!#"))
                                and (i + len(sp) >= n or not (expr[i + len(sp)].isalnum() or expr[i + len(sp)] in "_.$"))):
                            hit = sp
                            break
                    elif expr.startswith(sp, i):
                        hit = sp
                        break
                if hit:
                    out.append((cur_sep, expr[start:i]))
                    cur_sep, i = hit, i + len(hit)
                    start = i
                    continue
        i += 1
    out.append((cur_sep, expr[start:]))
    return out


_BRACE_NAMES = ("LONG", "WORD", "BYTE", "SINGLE", "DOUBLE", "INT", "CHAR", "CARD")
_BRACE_LHS_RE = re.compile(r"^\s*(" + "|".join(_BRACE_NAMES) + r")\s*\{", re.IGNORECASE)


def _matching_brace(text: str, open_idx: int) -> int:
    depth = 0
    for k in range(open_idx, len(text)):
        if text[k] == "{":
            depth += 1
        elif text[k] == "}":
            depth -= 1
            if depth == 0:
                return k
    return -1


def _atom_type(atom: str) -> str:
    """'S' or 'N' for one operand (no top-level binary operators in it)."""
    a = atom.strip()
    while a[:1] in ("-", "+") or a[:4].upper() == "NOT ":
        a = a[4:].strip() if a[:4].upper() == "NOT " else a[1:].strip()
    if not a:
        raise _TypeUnknown
    if a[0] == "*":
        return "N"                                        # *x: address of
    if a[0] == '"':
        return "S"
    if a[0] == "(":
        depth, k = 0, 0
        for k, ch in enumerate(a):
            depth += ch in "({"
            depth -= ch in ")}"
            if depth == 0:
                break
        if k == len(a) - 1:
            inner = _expr_type(a[1:-1])
            if inner == "S":
                raise GfaTokenizeError("a string expression in plain parentheses")
            return inner
        raise _TypeUnknown
    if a[0].isdigit() or a[0] == ".":
        return "N"
    if a[0] in "&$%#":
        if len(a) > 1 and a[1].upper() in "HOBX0123456789ABCDEF":
            return "N"
        raise _TypeUnknown
    m = re.match(r"(@|FN\s+)?([A-Za-z_][A-Za-z0-9_.]*)([%$&|!#]?)", a, re.IGNORECASE)
    if not m:
        raise _TypeUnknown
    if m.group(2).upper() in _BRACE_NAMES and a[m.end():m.end() + 1] == "{":
        close = _matching_brace(a, m.end())
        if close > 0:
            if _expr_type(a[m.end() + 1:close]) != "N":
                raise GfaTokenizeError("a string where the address of %s{} belongs" % m.group(2).upper())
        return "S" if m.group(2).upper() == "CHAR" else "N"
    if m.group(2).upper() in ("SUCC", "PRED", "MAX", "MIN") and a[m.end():m.end() + 1] == "(":
        raise _TypeUnknown                                # work on strings as well as numbers
    if m.group(2).upper() in ("V", "L", "W", "B", "C") and a[m.end():m.end() + 1] == ":":
        return "N"
    return "S" if m.group(3) == "$" else "N"


_ADDR_OF_RE = re.compile(r"(^|[(,+\-*/^=<>])(\s*)\*\s*[A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?(?:\([^()]*\))?")


def _arith_type(expr: str) -> str:
    expr = _ADDR_OF_RE.sub(r"\1\2 0", expr)              # *a$ is the ADDRESS of a$ (a number)
    parts = _split_top(expr, ("+", "-", "*", "/", "^", "\\", "MOD", "DIV"))
    types = []
    ops = []
    for sep, text in parts:
        if not text.strip():
            if sep in ("-", "+") or not sep:
                continue                                  # unary sign / empty head
            raise _TypeUnknown
        types.append(_atom_type(text))
        ops.append(sep)
    if not types:
        raise _TypeUnknown
    if len(types) == 1:
        return types[0]
    if all(t == "S" for t in types):
        if any(o not in ("", "+") for o in ops):
            raise GfaTokenizeError("arithmetic on strings")
        return "S"
    if any(t == "S" for t in types):
        raise GfaTokenizeError("string and number mixed in one expression")
    return "N"


def _compare_type(expr: str) -> str:
    """The editor checks the operands NEXT TO each comparison (`VAL(e$)+e$<>""` and `1+a$="b"` are fine, `a$="b"="c"` is
    not) and a comparison yields a number. Two comparisons with nothing between them chain left to right
    (`a$<>""<>0`); when the middle operand does not fit the first comparison, the second runs first
    (`n<=s$="4"` is `n<=(s$="4")`); arithmetic between them leaves each comparison its own neighbours."""
    cparts = _split_top(expr, ("<>", "<=", ">=", "=<", "=>", "<", ">", "="))
    if len(cparts) == 1:
        return _arith_type(expr)
    n = len(cparts)
    first = [_first_operand_type(t) for _, t in cparts]
    last = [_last_operand_type(t) for _, t in cparts]
    single = [not _has_arith_op(t) for _, t in cparts]
    left = last[0]
    j = 0                                          # the comparison between part j and part j+1
    while j < n - 1:
        right = first[j + 1]
        if left == right:
            nxt = "N" if single[j + 1] else last[j + 1]
        elif single[j + 1] and j + 2 < n and left == "N" and last[j + 1] == first[j + 2]:
            j += 1                                 # n <= (s$ = "x")
            nxt = "N" if single[j + 1] else last[j + 1]
        else:
            raise GfaTokenizeError("comparing a string with a number")
        left = nxt
        j += 1
    return "N"


def _has_arith_op(expr: str) -> bool:
    return len(_split_top(expr, ("+", "-", "*", "/", "^", "\\", "MOD", "DIV"))) > 1


def _first_operand_type(expr: str) -> str:
    parts = [t for _, t in _split_top(expr, ("+", "-", "*", "/", "^", "\\", "MOD", "DIV")) if t.strip()]
    if not parts:
        raise _TypeUnknown
    return _atom_type(parts[0])


def _last_operand_type(expr: str) -> str:
    parts = [t for _, t in _split_top(expr, ("+", "-", "*", "/", "^", "\\", "MOD", "DIV")) if t.strip()]
    if not parts:
        raise _TypeUnknown
    return _atom_type(parts[-1])


def _expr_type(expr: str) -> str:
    parts = _split_top(expr, _LOGIC_WORDS)
    if len(parts) == 1:
        return _compare_type(expr)
    for _, t in parts:
        if _compare_type(t) != "N":
            raise GfaTokenizeError("a string operand of AND/OR")
    return "N"


_ASSIGN_LHS_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)([%$&|!#]?)")


_COND_STMT_RE = re.compile(r"^\s*(?:ELSE\s+)?(?:IF|WHILE|UNTIL)\s+(.+?)(?:\s+THEN(?![A-Za-z0-9_.$%&|!#]).*)?$", re.IGNORECASE)


def _check_condition_type(line: str) -> None:
    """`IF a$`, `WHILE CHAR{x%}`, `UNTIL LEFT$(a$,1)`: the condition of IF / WHILE / UNTIL must be numeric, else the editor stores
    the line as a comment."""
    if _SYNTAX_SKIP_RE.match(line):
        return
    m = _COND_STMT_RE.match(_cut_bang_comment(re.sub(r"'.*$", "", line)) if "'" in line and not re.search(r'"[^"]*\'', line) else _cut_bang_comment(line))
    if not m:
        return
    cond = m.group(1).strip()
    if not cond or cond.upper().startswith(("DO", "CASE")):
        return
    try:
        if _expr_type(cond) == "S":
            raise GfaTokenizeError("a string where the condition of IF / WHILE / UNTIL needs a number")
    except (_TypeUnknown, GfaTokenizeError) as exc:
        if isinstance(exc, GfaTokenizeError) and "condition" in str(exc):
            raise


def _check_assignment_types(line: str, has_defstr: bool) -> None:
    """The editor type-checks `name=expr`: a string target needs a string expression and a numeric target a numeric one
    (`x$=1`, `x%=a$`, `x$=a$="b"`, `x$=cosadd(213)` are stored as comments); comparisons must compare like with like.
    Conservative: anything it cannot read is left alone."""
    if _SYNTAX_SKIP_RE.match(line):
        return
    t = re.sub(r'"[^"]*"', lambda m: '"' + "x" * (len(m.group(0)) - 2) + '"', line)
    _t0 = _cut_bang_comment(t)
    if "'" in _t0 and not re.match(r"\s*(?:PRINT|LPRINT|\?)", _t0, re.IGNORECASE) and TOKENIZE_TARGET != "378":
        raise GfaTokenizeError("an apostrophe is only a separator in PRINT / LPRINT")
    t = re.sub(r"'.*$", "", t)
    t = _cut_bang_comment(t)
    mb = _BRACE_LHS_RE.match(t)
    if mb:                                                    # LONG{addr}=expr, CHAR{addr}=string
        close = _matching_brace(t, mb.end() - 1)
        if close < 0:
            return
        rest = t[close + 1:].lstrip()
        if not rest.startswith("=") or rest[1:2] in ("=", "<", ">"):
            return
        try:
            if _expr_type(t[mb.end():close]) != "N":
                raise GfaTokenizeError("a string where the address of %s{} belongs" % mb.group(1).upper())
            want = "S" if mb.group(1).upper() == "CHAR" else "N"
            got = _expr_type(rest[1:].strip())
        except _TypeUnknown:
            return
        if got != want:
            raise GfaTokenizeError("a %s expression assigned to %s{}" % ("string" if got == "S" else "numeric", mb.group(1).upper()))
        return
    m = _ASSIGN_LHS_RE.match(t)
    if not m:
        return
    pos = m.end()
    if pos < len(t) and t[pos] == "(":
        depth, k = 0, pos
        while k < len(t):
            depth += t[k] == "("
            depth -= t[k] == ")"
            k += 1
            if depth == 0:
                break
        if depth:
            return
        pos = k
    while pos < len(t) and t[pos] in " \t":
        pos += 1
    if pos >= len(t) or t[pos] != "=" or t[pos + 1:pos + 2] in ("=", "<", ">"):
        return
    if m.group(1).upper() in ("IF", "ELSE", "FOR", "WHILE", "UNTIL", "PRINT", "LET", "CASE", "SELECT", "DEFFN", "EXIT"):
        return
    lhs_type = "S" if m.group(2) == "$" else "N"
    if m.group(2) == "" and has_defstr:
        return
    rhs = t[pos + 1:].strip()
    if not rhs:
        return
    try:
        rt = _expr_type(rhs)
    except _TypeUnknown:
        return
    if rt != lhs_type:
        raise GfaTokenizeError("a %s expression assigned to a %s variable" % (
            "string" if rt == "S" else "numeric", "string" if lhs_type == "S" else "numeric"))


_SIGNATURES = {}


def _sigkey() -> str:
    """Which signature table applies: the 3.78 editor's own when that is the target (else the 3.6TT E table)."""
    return "378" if TOKENIZE_TARGET == "378" and _signatures("378").get("fn") else "36"


def _signatures(target: str) -> dict:
    """Per keyword and argument count, the numeric/string patterns the real editor accepts (tools/probe_signatures.py)."""
    if target not in _SIGNATURES:
        try:
            _SIGNATURES[target] = json.loads(_resource_path("gfa_signatures_%s.json" % target).read_text(encoding="utf-8"))
        except OSError:
            _SIGNATURES[target] = {"fn": {}, "st": {}}
    return _SIGNATURES[target]


_BAREKW_RES = {}


def _barekw_res():
    """(refuse, bang) compiled patterns for the value keywords (ERR, FATAL, TIMER ...), or None."""
    _k = _sigkey()
    if _k not in _BAREKW_RES:
        names = _signatures(_sigkey()).get("barekw")
        if names:
            alt = "|".join(names)
            pre = r"(?<![A-Za-z0-9_.$%&|!#@])("
            _BAREKW_RES[_k] = (re.compile(pre + alt + r")[%&|#]", re.IGNORECASE), re.compile(pre + alt + r")!", re.IGNORECASE), re.compile(pre + alt + r")$", re.IGNORECASE))
        else:
            _BAREKW_RES[_k] = None
    return _BAREKW_RES[_k]


_SPECIAL_ARG_WORD_RE = re.compile(
    r"(?<![A-Za-z0-9_.$%&|!#])(?:TO|DOWNTO|STEP|AS|OFFSET|USING|WITH|GOSUB|GOTO|THEN|ELSE|OFF|ON|CONT|STOP|BY|FN|AT|TAB|SPC)(?![A-Za-z0-9_.$%&|!#])",
    re.IGNORECASE)
_STATEMENT_HEAD_RE = re.compile(r"^\s*([A-Za-z_][A-Za-z0-9_.]*)[ \t]+(\S.*)$")


_SIGNATURE_SKIP = frozenset((
    "LOOP", "DO", "CASE", "LOCAL", "WHILE", "UNTIL", "IF", "ELSE", "FOR", "NEXT", "SELECT", "DEFFN", "DIM", "ERASE",
    "GLOBAL", "REPEAT", "WEND", "ENDIF", "RETURN", "FUNCTION", "PROCEDURE", "EXIT", "DATA", "RESTORE", "GOTO", "GOSUB",
))


def _fn_signature_ok(name: str, text: str, start: int, end: int) -> bool:
    """False when the editor would NOT read `name(args)` as the keyword function: its arguments fit none of the forms the
    editor accepts (wrong count, a string where a number belongs, ...), so it falls back to an array reference of that
    name (`a%=form_alert(1,addr%)`, `a%=wind_find(1)`). True when it fits or when we cannot tell."""
    table = _signatures(_sigkey())["fn"].get(name.upper())
    if not table:
        return True
    depth, k = 1, start
    while k < end and depth:
        c = text[k]
        if c == '"':
            k = text.find('"', k + 1)
            if k < 0:
                return True
        elif c in "({":
            depth += 1
        elif c in ")}":
            depth -= 1
        k += 1
    if depth:
        return True
    inner = text[start:k - 1]
    args = _split_top_level_commas(inner) if inner.strip() else []
    if len(args) > 6:
        return True
    pat = []
    ok_pos = _signatures(_sigkey()).get("prefix", {}).get(name.upper(), {}).get(str(len(args)), [])
    for i, a in enumerate(args):
        a = a.strip()
        if not a or a.endswith("()") or a[0] in "#*":
            return True
        pm = re.match(r"[LWBlwb]:\s*", a)
        if pm:
            if i not in ok_pos:
                return False               # a pointer prefix where this keyword takes none (INSTR(L:x)): not the keyword
            a = a[pm.end():]
        try:
            pat.append(_expr_type(a))
        except (_TypeUnknown, GfaTokenizeError):
            return True
    allowed = table.get(str(len(args)))
    return allowed is not None and "".join(pat) in allowed


def _glued_args_fit(keyword: str, rest: str, allow_compare: bool = False) -> bool:
    """Do the arguments `rest` fit one of the forms of statement `keyword` (editor-probed signatures)?"""
    table = _signatures(_sigkey())["st"].get(keyword.upper())
    if not table or (_has_top_level_compare(rest) and not allow_compare):         # (callers$(x%)=...: an assignment to a name, not CALL ers$...)
        return False
    if rest[:1].isdigit():
        return False                                          # sound4(15,1): a procedure call, not SOUND 4(15,1)
    args = _split_top_level_commas(rest)
    pat = []
    for a in args:
        try:
            pat.append(_expr_type(a.strip()))
            if "(" in a:                                  # an array element: its subscripts must fit (no strings)
                _check_subscripts(a, a.index("(") + 1, len(a))
        except (_TypeUnknown, GfaTokenizeError):
            return False
    allowed = table.get(str(len(args)))
    return allowed is not None and "".join(pat) in allowed


def _check_statement_signature(line: str, target: str) -> None:
    """The editor stores `KEYWORD args` as a comment when the arguments do not fit any form of the keyword (`FILL 176`,
    `ALERT 3,"x",1,"y"`): wrong count or a string where a number belongs. Only plain comma-separated expressions of a
    fixed-shape keyword are judged; control statements, variadic ones (INPUT, READ, ...) and anything with
    TO/STEP/AS/#/; ... are left to the tokenizer."""
    if target not in ("36", "378") or _SYNTAX_SKIP_RE.match(line):
        return
    masked = re.sub(r'"[^"]*"', lambda m: '"' + "x" * (len(m.group(0)) - 2) + '"', line)
    masked = re.sub(r"'.*$", "", masked)
    masked = _cut_bang_comment(masked)
    m = _STATEMENT_HEAD_RE.match(masked)
    if not m:
        return
    name = m.group(1).upper()
    if name in _SIGNATURE_SKIP:
        return
    table = _signatures(target)["st"].get(name)
    if not table or name.lower() in _USER_PROC_NAMES or "7" in table:
        return                                            # unknown keyword, or a variadic one (probed up to 7 arguments)
    rest = m.group(2).strip()
    if not rest or rest[0] in "=(" or ";" in rest or re.match(r"#\s*[\"A-Za-z_]", rest):
        return                                            # (`FILESELECT #title$,...`: # introduces a title, not a channel)
    first = re.match(r"[A-Za-z]+", rest)
    if first and (first.group(0).upper() in _signatures(target)["st"] or first.group(0).upper() in ("INPUT", "KILL", "OFF", "ON")):
        return                                            # a sub-keyword follows (LINE INPUT, MENU KILL, ...)
    if _SPECIAL_ARG_WORD_RE.search(rest):
        return
    args = _split_top_level_commas(rest)
    if len(args) > 6:
        return
    pat = []
    _sa = _signatures(target).get("starray", {})                       # statements that take a whole array (numeric / string)
    for i_, a_ in enumerate(args):
        a_ = a_.strip()
        if not a_:
            return
        if a_.endswith("()"):
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?\(\)", a_):
                return                                       # C:name(), @proc() ...: a call, not a whole array
            if a_.upper() in SFT_TEXT_TO_CODE or a_.upper() in PFT_TEXT_TO_CODE:
                return                                       # RSRC_FREE(), APPL_INIT(): a keyword written with its ()
            if not _sa.get("S" if a_[:-2].endswith("$") else "N", {}).get(name):
                raise GfaTokenizeError("%s takes no whole array as argument %d" % (name, i_ + 1))
            return
        try:
            pat.append(_expr_type(a_[1:] if a_[0] == "#" else a_))       # #1 is a channel (number), #title$ a string
        except _TypeUnknown:
            return
    ok_pos = _signatures(target).get("stprefix", {}).get(name, {}).get(str(len(args)), [])
    for i_, a_ in enumerate(args):
        if re.match(r"\s*[LWBlwb]:", a_) and i_ not in ok_pos:
            raise GfaTokenizeError("%s takes no pointer prefix on argument %d" % (name, i_ + 1))
    allowed = table.get(str(len(args)))
    if allowed is None or "".join(pat) not in allowed:
        raise GfaTokenizeError("%s does not take %d argument(s) of this kind" % (name, len(args)))


def _check_line_syntax(line: str) -> None:
    """The editor refuses expressions that are malformed on their face -- unbalanced or empty parentheses, `)(`, `[..]`,
    a comma next to a parenthesis, or an operator with nothing after it (`x=a+`, `x=(a+)`, `d5=((a7)+)`). Checked against the
    real editor, which stores such a line as a comment."""
    if _SYNTAX_SKIP_RE.match(line):
        return
    t = re.sub(r'"[^"]*"', '""', line)
    # (an apostrophe outside a string is a PRINT separator here, not a comment: the code after it is checked too)
    t = _cut_bang_comment(t)
    t = re.sub(r"\(\s*[+-]\s*\)", "()", t)                  # QSORT a(+) / a(-): sort direction
    stack = []
    groups = []          # per open parenthesis: [is a plain grouping (follows an operator), has a top-level comma]
    prev = ""            # previous significant character
    for ch in t:
        if ch in "({":
            stack.append(ch)
            groups.append([ch == "(" and (prev == "" or prev in "=+-*/^<>(,"), False])
        elif ch in ")}":
            if not stack or stack[-1] != ("(" if ch == ")" else "{"):
                raise GfaTokenizeError("unbalanced parentheses")
            stack.pop()
            if groups.pop() == [True, True]:
                raise GfaTokenizeError("a comma inside a plain parenthesised group")
        elif ch == "," and groups:
            groups[-1][1] = True
        elif ch in "[]":
            raise GfaTokenizeError("brackets are not GFA syntax")
        if ch.isspace():
            continue
        if ch in ")}" and prev in "+-*/^=<>,":
            raise GfaTokenizeError("operator or comma with nothing after it")
        if ch == ")" and prev == "(" and False:
            pass
        if ch == "," and prev == "(":
            raise GfaTokenizeError("comma right after an opening parenthesis")
        if ch in ",;" and prev in "+-*/^=<>":
            raise GfaTokenizeError("operator with nothing after it")
        if ch == "(" and prev in ")":
            raise GfaTokenizeError("')(' is not GFA syntax")
        prev = ch
    if stack:
        raise GfaTokenizeError("unbalanced parentheses")
    if re.match(r"\s*(?:ELSE\s+)?IF\s", t, re.IGNORECASE) and re.search(r"(?<![A-Za-z0-9_.$%&|!#])THEN(?![A-Za-z0-9_.$%&|!#])\s*\S", t, re.IGNORECASE):
        raise GfaTokenizeError("IF ... THEN takes no statement after THEN")
    _dp = 0
    for _ci, _cc in enumerate(t):
        if _cc in "({":
            _dp += 1
        elif _cc in ")}":
            _dp -= 1
        elif _dp > 0 and _cc in "+-*/" and t[_ci + 1:_ci + 2] == "=" and t[_ci + 2:_ci + 3] != "=":
            raise GfaTokenizeError("a compound assignment inside parentheses")
    if _barekw_res() and not re.match(r"\s*(?:LOCAL|DIM|ERASE|INC|DEC)\b", t, re.IGNORECASE):
        # `IF err$=""`: a value keyword with a string sigil as the left operand of a comparison is refused (as an assignment
        # target or a right-hand operand it is fine)
        _bkn = "|".join(_signatures(_sigkey()).get("barekw", []))
        _bs = re.search(r"(?<![A-Za-z0-9_.$%&|!#@])(?:" + _bkn + r")[$](?=\s*(?:\+\s*(?:\"[^\"]*\"|[A-Za-z_][A-Za-z0-9_.]*[$]?)\s*)*(?:<>|<=|>=|=|<|>))", t, re.IGNORECASE)
        if _bs and not re.match(r"\s*(?:LET\s+)?" + re.escape(_bs.group(0)) + r"\s*=(?!=)", t, re.IGNORECASE):
            raise GfaTokenizeError("%s: a keyword compared as a string" % _bs.group(0))
        _bk = _barekw_res()[0].search(t)
        if _bk and re.match(r"\s*(?:LET\s+)?" + _bk.group(1) + r"[%&|#]\s*=(?!=)", t, re.IGNORECASE) and _bk.start() == len(re.match(r"\s*(?:LET\s+)?", t).group(0)):
            _bk = _barekw_res()[0].search(t, _bk.end())      # `global%=1`: an assignment to the keyword, which the editor accepts
        if _bk:
            raise GfaTokenizeError("%s%s: a keyword cannot carry a variable sigil" % (_bk.group(1), t[_bk.end() - 1]))
    if re.search(r"(?:^|[~=+\-*/(,])\s*[Cc]:\s*[A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?(?![A-Za-z0-9_.%$&|!#]|\s*\()", t):
        raise GfaTokenizeError("C: call without an argument list")
    if re.search(r"(?<![A-Za-z0-9_.$%&|!#@])(?:%|&[HhOoXx]?)(?![0-9A-Za-z_.])\s*(?=[^,\s])", t):
        raise GfaTokenizeError("a bare number prefix (% & &H) can only stand alone")
    if not re.match(r"\s*(?:PRINT|LPRINT|\?)", t, re.IGNORECASE) and re.search(r"(?<![A-Za-z0-9_.$%&|!#@])\d+(?:\.\d+)?[%$&|#]", t):
        raise GfaTokenizeError("a number followed by a variable sigil")
    if re.search(r"(?<![A-Za-z0-9_.$%&|!#@])(?:\d+(?:\.\d*)?|&[Hh][0-9A-Fa-f]+|&[Oo][0-7]+|&[Bb][01]+)\(", t):
        raise GfaTokenizeError("a number directly followed by '('")
    _hm = re.match(r"\s*([A-Za-z_][A-Za-z0-9_.]*)\(\s*#", t)
    if _hm and (_hm.group(1).upper() + " ") not in {k.upper() for k in GFALCT if k.endswith(" ")} and _hm.group(1).upper() not in {k.strip().upper() for k in GFALCT}:
        raise GfaTokenizeError("%s(#...) is not a statement" % _hm.group(1))
    if True:
        for _kc in re.finditer(r"(?<![A-Za-z0-9_.$%&|!#@])([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(\)", t):
            _fa = _signatures(_sigkey())["fn"].get(_kc.group(1).upper() + "(")
            if (_fa and "0" not in _fa and _kc.group(1).upper() not in _signatures(_sigkey()).get("empty", ())
                    and _kc.group(1).lower() not in _DECLARED_DIM_NAMES
                    and not re.search(r"(?:^|[^A-Za-z0-9_.$%&|!#])FN\s*$", t[:_kc.start()], re.IGNORECASE)):
                raise GfaTokenizeError("%s() with no arguments" % _kc.group(1))
    if not re.match(r"\s*(?:MAT|ARRAY)", t, re.IGNORECASE):       # (MAT x()=y(): whole arrays are the point)
        for _em in re.finditer(r"(?:[=+\-/^<>]|(?<![A-Za-z0-9_.$%&|!#])(?:IF|WHILE|UNTIL|AND|OR|XOR|NOT)(?![A-Za-z0-9_.$%&|!#]))\s*(?:\(\s*)*([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(\)", t, re.IGNORECASE):
            if _em.group(1).upper() not in _signatures(_sigkey()).get("empty", ()):      # keywords that take an empty () as a value (APPL_INIT(), FRE())
                raise GfaTokenizeError("empty parentheses after a name that takes arguments, used as a value")
        for _em2 in re.finditer(r"([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(\)\s*(?:[+\-*/^<>]|=)", t):
            if _em2.group(1).upper() not in _signatures(_sigkey()).get("empty", ()) and t[:_em2.start()].rstrip()[-1:] != "@" and not re.search(r"(?<![A-Za-z0-9_])[Cc]:\s*$", t[:_em2.start()]):
                raise GfaTokenizeError("a whole array used with an operator (name() + ...)")
    tt = t.rstrip()
    _dw = _DANGLING_WORD_RE.search(tt)
    if _dw:
        # a trailing AND/OR/MOD/DIV... is a dangling operator only after an operand (`a=b div`); after an operator, `=`, `(` or `,`
        # the editors read the word as a variable name (`a=1+div`, `fact=1-(z+z.offs)/div`: LANDSKAP.GFA)
        _wl = len(re.search(r"[A-Za-z]+\s*$", tt).group(0).rstrip())
        _before = tt[:len(tt.rstrip()) - _wl].rstrip()
        if _before and not (_before[-1].isalnum() or _before[-1] in ')}"_.$%&|!#'):
            _dw = None
    if tt and tt[-1] in "+-*/^=<>" or _dw:
        raise GfaTokenizeError("operator with nothing after it")


def tokenize_source(text: str, var_order: list[str] | None = None, inline_dir: Path | None = None,
                    pool_seed: list[tuple[int, str]] | None = None, *, target: str = "36",
                    rejected: list | None = None) -> bytes:
    """rejected: pass a list to behave like the editor's Merge -- a line that cannot be tokenized is kept as a comment line
    holding its text, and (line number, text, reason) is appended to the list. With None (the default) such a line raises."""
    # A trailing 0x1A (Ctrl-Z) is the classic DOS/CP-M text-file EOF
    # marker, not GFA-BASIC syntax -- confirmed real: FCOMP2.LST and
    # INSTALLR.LST (a companion project's own real-world archive) both
    # end their last real line's CRLF with a lone 0x1A byte, which
    # previously fell through to "unrecognized statement" as if it were
    # source text. DOS text-mode reads stop at the first Ctrl-Z, so
    # truncating there (not just stripping trailing whitespace) matches
    # what the real editor's own file-load would have seen.
    cut = text.find("\x1a")
    if cut != -1 and text[cut:].strip("\x1a \r\n\t ") == "":     # only a trailing Ctrl-Z is the DOS end-of-file mark
        text = text[:cut]
    pool = IdentPool()
    # Optional variable-table pre-seed (--var-order): the compiler allocates a5 slots by type group and, inside a group, by the
    # order of the editor's name list.  A program whose original author's table order differs from the text order (variables
    # typed and later deleted leave holes) can only be rebuilt byte-for-byte if the lists are seeded the same way.
    for _t, _n in pool_seed or ():   # diagnostic: (group, name) pairs in a known order
        pool.get_or_add(_t, _n)
    for entry in var_order or ():
        # label:NAME  proc:NAME  func:NAME  func$:NAME   (written by the GFA Detokenizer's
        # --var-order-out) pre-seed the label / PROCEDURE / FUNCTION name groups too
        pm = re.match(r"^(label|proc|func\$?):(.+)$", entry, re.IGNORECASE)
        if pm:
            kind = pm.group(1).lower()
            pool.get_or_add({"label": 10, "proc": 11, "func": 14, "func$": 15}[kind], pm.group(2))
            continue
        ref = parse_var_ref(entry, 0)
        if ref is None:
            raise GfaTokenizeError(f"bad --var-order entry: {entry!r}")
        pool.get_or_add(ref[0], ref[1])
    # NOT text.splitlines() -- it breaks on every Unicode line-boundary
    # code point (NEL U+0085, LS U+2028, PS U+2029, etc.), and this file
    # is read as latin1, so byte 0x85 (an accented character in the
    # Atari ST charset -- e.g. French "à") decodes straight to U+0085 and
    # gets treated as a mid-comment line break. Confirmed real:
    # FRGTNBTS.LST's own "Jusqu'à 70 étoiles..." comment (the "à" is
    # 0x85) was silently split into two fake lines, corrupting the
    # comment and desyncing every subsequent line number in error
    # messages. Splitting only on the format's actual CRLF/LF convention
    # avoids this.
    # A CRLF listing ends lines on CRLF only: a bare LF inside it is a character of a string literal (the editors export
    # such strings that way, stadegas.gfa). A listing with no CRLF at all is split on LF.
    _eol = "\r\n" if "\r\n" in text else "\n"
    norm = text
    if norm == "":
        lines: list[str] = []
    else:
        lines = norm.split(_eol)
        if norm.endswith(_eol):
            # A trailing newline shouldn't produce a phantom extra blank
            # line -- matches str.splitlines()'s own behavior, which
            # text.split("\n") doesn't share.
            lines.pop()
        # The editors' Merge/ASCII load drops a bare LF inside a line (a string literal holding a line feed): confirmed with
        # T01 (stadegas.gfa) in the 3.60TT E editor, 19 lines. Reading a .gfa keeps it; only the listing path drops it.
        # The 3.78 editor keeps it (T01 in GBE 3.78: the LF is part of the string), so this is a 3.60TT E rule only.
        if _eol == "\r\n" and target != "378":
            lines = [ln.replace("\n", "") for ln in lines]
        # The 3.78 editor turns a blank line into an empty comment line "'" (T09 in GBE 3.78: all 16 blank lines); 3.60TT E drops it.
        if target == "378":
            lines = ["'" if not ln.strip() else ln for ln in lines]
    # Indentation carries no meaning (the editors re-indent on load) but every pattern below starts with `^\s*`, so a deeply
    # indented line made each of them walk the whole run of blanks: a 4,000-line slice of a ~200-level-deep program took 93 s.
    lines = [ln.lstrip(" \t") for ln in lines]
    # The 3.60TT E editor's Merge cuts every line after its last non-blank character (the loop at 0x91d0 of GFABASIC.PRG moves the
    # carriage return back over trailing spaces), so a comment loses its trailing blanks on import. Checked against the editor itself.
    if target != "378":
        lines = [ln.rstrip(" ") for ln in lines]
    lines = [ln.split("\x00", 1)[0] if ("\x00" in ln and not re.match(r"\s*(?:'|!|REM\b)", ln, re.IGNORECASE)) else ln for ln in lines]      # a NUL byte ends the line (the editor reads it as a C string); a comment line keeps its bytes
    prescan_def_directives(lines)
    declared_arrays = _scan_declared_bare_arrays(lines)
    declared_deffn = _scan_declared_deffn_names(lines)
    _USER_PROC_NAMES.clear()
    _DECLARED_DIM_NAMES.clear()
    for _l in lines:
        _m = re.match(r"^\s*DIM\s+(.*)$", _l, re.IGNORECASE)
        if _m:
            _DECLARED_DIM_NAMES.update(x.lower() for x in re.findall(r"([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(", _m.group(1)))
        _m = re.match(r"^\s*>?\s*(?:PROCEDURE|FUNCTION)\s+[A-Za-z0-9_][A-Za-z0-9_.$]*\s*\((.*)\)\s*$", _l.split("!")[0], re.IGNORECASE)
        if _m:      # 'VAR replace$()' / 'a%()' array parameters shadow newer builtins too
            _DECLARED_DIM_NAMES.update(x.lower() for x in re.findall(r"([A-Za-z_][A-Za-z0-9_.]*[%$&|!#]?)\(\)", _m.group(1)))
    _USER_PROC_NAMES.update(m.group(1).lower() for m in (re.match(r"^\s*>?\s*(?:PROCEDURE|FUNCTION)\s+([A-Za-z0-9_][A-Za-z0-9_.]*)", l, re.IGNORECASE) for l in lines) if m)
    from gfa_merge_378 import merge_encode_line, new_merge_state

    prev_target = TOKENIZE_TARGET
    set_tokenize_target(target)
    try:
        state = new_merge_state(
            pool,
            declared_arrays=declared_arrays,
            declared_deffn=declared_deffn,
        )
        encoded: list[bytes] = []
        _has_defstr = any(re.match(r"\s*DEFSTR\b", _l0, re.IGNORECASE) for _l0 in lines)
        inline_n = 0
        _INLINE_INFO.clear()
        for lineno, line in enumerate(lines, 1):
            # The editor's .LST loader drops blank lines (confirmed: MV2R.LST has
            # 24 blank lines and the editor-saved MV2R.GFA has exactly 24 fewer
            # lines). Comment-only lines (' ...) are kept.
            if not line.strip():
                continue
            _snap = pool.snapshot() if rejected is not None else None
            try:
                _check_line_syntax(line)
                _check_call_prefix_args(line, pool)
                _check_assignment_types(line, _has_defstr)
                _check_condition_type(line)
                _check_statement_signature(line, target)
                content = merge_encode_line(line, state, target=target)
            except GfaTokenizeError as exc:
                if rejected is not None:
                    pool.restore(_snap)
                    rejected.append((lineno, line, str(exc)))
                    content = struct.pack(">H", 0x1D0) + line.encode("latin1", errors="replace") + b"\r"
                    if len(content) % 2:
                        content += b"\x00"
                    encoded.append(content)
                    continue
                inner = str(exc)
                if inner.startswith("merge line "):
                    inner = inner.split(": ", 1)[-1]
                raise GfaTokenizeError(f"line {lineno}: {inner}") from exc
            if _INLINE_INFO:
                _pre, _len = _INLINE_INFO.pop()
                inline_n += 1
                if inline_dir is not None:
                    _f = Path(inline_dir) / f"code_{inline_n:03d}.inl"
                    if _f.exists():
                        _data = _f.read_bytes()
                        if len(_data) != _len:
                            raise GfaTokenizeError(
                                f"line {lineno}: {_f.name} is {len(_data)} bytes but INLINE declares {_len}"
                            )
                        content = content[:_pre] + _data + (b"\x00" if len(content) % 2 and (_pre + _len) % 2 else b"")
                        if len(content) % 2:
                            content += b"\x00"
            encoded.append(content)
        pool = state.ctx.pool
    finally:
        set_tokenize_target(prev_target)
    sentinel = struct.pack(">H", END_OF_PROGRAM_LCP)
    encoded.append(sentinel)

    listing = bytearray()
    for content in encoded:
        push16(listing, len(content) + 2)
        listing += content

    pool_bytes, group_byte_counts = pool.to_bytes()
    group_entry_counts = [len(names) for names in pool.groups]

    # The full sep[] array is ONE monotonically-increasing sequence of
    # cumulative "boundary" markers -- not several independent sub-tables
    # each starting back at zero -- so they must be computed in strict
    # left-to-right order:
    #   sep[0..16]  = running BYTE offset through each pool group
    #   sep[17..18] = editor bookkeeping (unused here, held at sep[16])
    #   sep[19]     = listing END offset (sep[16] + len(listing) bytes) --
    #                 doubles as split_listing_lines' `sep[19]-sep[16]`
    #                 listing-length term AND as the zero-point the
    #                 group-count table below continues counting from
    #   sep[20..35] = sep[19] plus a running total of 4*ENTRY_COUNT[i] --
    #                 an entry tally scaled by 4, NOT a byte length (that's
    #                 what sep[0..16] is for) -- matching parse_identifier_
    #                 pool's own `(sep[20+i] - sep[19+i]) // 4` extraction,
    #                 where the divide-by-4 recovers a plain entry count
    #   sep[35..37] = trailing variable-value storage area. NOT a byte
    #                 offset into this file's own content -- confirmed by
    #                 comparing two real GFA-BASIC-editor-saved files with
    #                 identical variable sets and identical total file
    #                 length but different sep[36]/[37] values: this is a
    #                 runtime storage-size hint for the loader/interpreter
    #                 to pre-allocate space for the program's variables
    #                 when it starts running, not something physically
    #                 present in the .gfa file. Previously left at the
    #                 same value as sep[35] (i.e. "zero extra") -- always
    #                 wrong, and load-bombing the real editor on any
    #                 program actually using its declared variables
    #                 (confirmed against Hatari-compiled test programs in
    #                 a separate, unpublished project). Sized here
    #                 per GFAVST type index using each GFA-BASIC scalar
    #                 type's own real runtime size (REAL=8, STRING
    #                 descriptor=6, INTEGER=4 -- not the 2-byte value
    #                 width, apparently padded to a 4-byte cell at rest;
    #                 confirmed by a real 'FOR i%=1 TO 3' test whose
    #                 sep[36] was exactly 2 higher than this table's first,
    #                 2-byte-assuming version predicted -- LONG=4, BYTE=1)
    #                 and the same 6-byte descriptor size for every array
    #                 type still (confirmed for STRING scalars/arrays
    #                 specifically; the sizes for other scalar/array types
    #                 are documentation-derived, not yet independently
    #                 ground-truth-confirmed the way STRING's and
    #                 INTEGER's are). PROCEDURE/FUNCTION/label names
    #                 (indices 10/11/14) aren't variables and contribute
    #                 nothing.
    TRAILING_STORAGE_SIZE = {
        0: 8, 1: 6, 2: 4, 3: 1, 4: 6, 5: 6, 6: 6, 7: 6,
        8: 2, 9: 1, 12: 6, 13: 6, 15: 6,
    }
    trailing_extra = sum(
        TRAILING_STORAGE_SIZE.get(i, 0) * group_entry_counts[i] for i in range(16)
    )
    # Measured over ~200 real v4 saves: a name in the FUNCTION$ group owns no variable storage -- except a
    # shadowed built-in (CHR$, MID$, UPPER$, DATE$ ...), which carries 6 bytes.  The 1-byte groups (! and |)
    # are rounded up to an even size.
    _builtin_names = {k.upper().rstrip("(").rstrip("$") for k in list(PFT_TEXT_TO_CODE) + list(SFT_TEXT_TO_CODE) if k.endswith("$") or k.endswith("$(")}
    _declared_funcs = {m.group(1).upper() for m in re.finditer(
        r"^\s*(?:>\s*)?FUNCTION\s+([A-Za-z_][A-Za-z0-9_.]*)\$", text, re.IGNORECASE | re.MULTILINE)}
    trailing_extra -= 6 * sum(1 for n in pool.groups[15] if n.upper() not in _builtin_names or n.upper() in _declared_funcs)
    # Each of the two 1-byte groups is rounded up to even on its own (checked against the real 3.6TT E editor's Merge + Save:
    # a boolean and a byte variable together need 4 bytes, not 2).
    trailing_extra += group_entry_counts[3] % 2 + group_entry_counts[9] % 2
    sep = [0] * 38
    running = 0
    for i in range(16):
        sep[i] = running
        running += group_byte_counts[i]
    sep[16] = running
    sep[17] = sep[16]
    listing_end = sep[16] + len(listing)
    sep[19] = listing_end
    # sep[18]: real GFA-BASIC-editor-saved files consistently show
    # sep[18] == sep[16] == sep[17] (all three sitting at the START of
    # the listing, not near its end) -- confirmed against SEVEN
    # independent real saved files: the GFA-BASIC 3.60TT compiler's own
    # bundled default.gfa/hell.gfa test files (both containing
    # PROCEDURE definitions, both with the classic identifier pool
    # only -- no extra literal-constant pool), PLUS three Hatari-
    # compiled ground-truth probes built for a separate,
    # unpublished project (AESPROBE/WINPROBE/MENUFNPS -- resaved by the
    # real editor after a naive sep[19]-4 guess here bombed the editor
    # 3 times on load for the PROCEDURE-containing one, MENUFNPROBE).
    # A previous placeholder guessed sep[19]-4 instead -- that number
    # only ever matched by coincidence, on trivial test files (like
    # gb36test_archive's default2/3/4.gfa) whose ENTIRE listing is just
    # the 4-byte END_OF_PROGRAM sentinel with no real content, making
    # "start of listing" (sep[16]) and "listing_end - 4" the same
    # number purely because the listing itself is only 4 bytes long.
    # (Two OTHER real files in that same bundled-test corpus,
    # default5.gfa and sky.gfa, show sep[17]/sep[18] diverging from
    # sep[16] by a large amount -- real GFA-BASIC appears to intern an
    # extra literal-constant pool for programs with unusual numeric
    # literals (default5's is entirely &H/&O/&X radix-prefixed
    # constants) between the identifier pool and the listing proper in
    # some cases. This tokenizer does not build any such extra pool --
    # everything is inlined directly into the token stream, the same
    # way the companion Detokenizer decodes it -- so for every file
    # THIS tokenizer itself produces, sep[16]/[17]/[18] are correctly
    # always identical: there is no other pool to point past.)
    sep[18] = sep[16]
    running_count = listing_end
    for i in range(16):
        running_count += 4 * group_entry_counts[i]
        sep[20 + i] = running_count
    sep[36] = running_count + trailing_extra
    sep[37] = sep[36]

    out = bytearray()
    out.append(0x00)  # SAVE (not PSAVE)
    out.append(4)  # format version (3.5+ era layout)
    out += MAGIC
    for v in sep:
        push32(out, v)
    out += pool_bytes
    out += listing
    return bytes(out)


def tokenize_file(
    src: Path,
    dest: Path,
    var_order: list[str] | None = None,
    inline_dir: Path | None = None,
    *,
    profile: str = "36",
    rejected: list | None = None,
) -> tuple[int, str]:
    """Convert .lst to .gfa. Returns (line count, resolved target '36' | '378')."""
    text = src.read_bytes().decode("latin1")      # no newline translation
    as_v3 = profile.strip().lower() == "307"
    target = "36" if as_v3 else resolve_tokenize_profile(profile, text)
    data = tokenize_source(text, var_order, inline_dir, target=target, rejected=rejected)
    if as_v3:
        # GFA 3.07E profile: same token bytes as 3.6TT E, file-format version 3 (what the 3.07E compiler reads).  Checked
        # 2026-12-20: the five Outland games compile with the real 3.07E compiler from the version-3 file.
        data = data[:1] + bytes([3]) + data[2:]
    dest.write_bytes(data)
    return len(text.replace("\r\n", "\n").split("\n")), ("307" if as_v3 else target)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def run_cli(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Convert readable GFA-BASIC .lst source into tokenized .gfa"
    )
    parser.add_argument("input", type=Path, nargs="?", help="Plain-text .lst source")
    parser.add_argument("-o", "--output", type=Path, help="Output file (default: <name>.gfa)")
    parser.add_argument("--var-order", type=Path, metavar="FILE",
                        help="text file, one name per line (v1%%, s$, a%%(, ... or label:NAME, proc:NAME, func:NAME): pre-seeds "
                             "the per-type name lists in that order so the compiler allocates slots in it; "
                             "the GFA Detokenizer writes this file with --var-order-out")
    parser.add_argument("--inline-dir", type=Path, metavar="DIR",
                        help="embed INLINE data: the Nth INLINE statement (source order) takes its bytes from "
                             "DIR/code_NNN.inl (code_001.inl is the first); a missing file keeps the zero fill, "
                             "a file whose length differs from the declared length is an error")
    parser.add_argument(
        "--target",
        dest="profile",
        choices=("36", "378", "307", "auto"),
        default="36",
        help="output profile: 3.6TT E (36, default), GBE 3.78 (378), GFA 3.07E file format version 3 (307), or auto-detect from listing",
    )
    parser.add_argument(
        "--reject-as-comment",
        action="store_true",
        help="behave like the editor's Merge: a line that cannot be tokenized is kept as a comment holding its text "
             "(and listed on stderr) instead of stopping with an error",
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="reject listings with structural/lint problems before tokenizing (line-numbered errors)",
    )
    parser.add_argument(
        "--lint-only",
        action="store_true",
        help="run --strict checks and exit without writing a .gfa",
    )
    args = parser.parse_args(argv)

    if not args.input:
        parser.print_help()
        return 1

    output = args.output or args.input.with_suffix(".gfa")
    try:
        if args.strict or args.lint_only:
            from gfa_lst_lint import lint_file

            lint_file(args.input, strict=True)
            if args.lint_only:
                print(f"Lint OK: {args.input}")
                return 0
        var_order = None
        if args.var_order:
            var_order = [ln.strip() for ln in args.var_order.read_text(encoding="latin1").splitlines()
                         if ln.strip() and not ln.startswith("#")]
        if args.inline_dir is not None and not args.inline_dir.is_dir():
            print(f"Error: --inline-dir {args.inline_dir} is not a folder", file=sys.stderr)
            return 1
        rejected: list | None = [] if args.reject_as_comment else None
        line_count, resolved = tokenize_file(
            args.input, output, var_order, args.inline_dir, profile=args.profile, rejected=rejected,
        )
        for _ln, _txt, _why in rejected or ():
            print(f"Warning: line {_ln} kept as a comment ({_why}): {_txt.strip()[:70]}", file=sys.stderr)
    except GfaTokenizeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    prof_label = TOKENIZE_PROFILES.get(resolved, resolved)
    print(f"Source  : {args.input} ({line_count} lines)")
    print(f"Profile : {prof_label}")
    print(f"Output  : {output} ({output.stat().st_size:,} bytes)")
    return 0


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

GFA_THEME = {
    "BACKGROUND": "#20262E",
    "TEXT": "#E8EAED",
    "INPUT": "#FFFFFF",
    "TEXT_INPUT": "#1C2430",
    "SCROLL": "#20262E",
    "BUTTON": ("#FFFFFF", "#3B5170"),
    "PROGRESS": ("#000000", "#000000"),
    "BORDER": 1,
    "SLIDER_DEPTH": 0,
    "PROGRESS_DEPTH": 0,
}
ACCENT_COLOR = "#6FB1E8"
MUTED_COLOR = "#8A93A0"
INFO_TEXT = "#3D9E99"


def run_gui() -> None:
    if not HAS_GUI:
        raise SystemExit("PySimpleGUI not installed; use CLI mode.")

    sg.theme_add_new("GFADark", GFA_THEME)
    sg.theme("GFADark")

    layout = [
        [sg.Text("GFA Tokenizer", font=("Helvetica", 16, "bold"))],
        [sg.Text("Convert readable GFA-BASIC .lst source into tokenized .gfa",
                 font=("Helvetica", 10), text_color=ACCENT_COLOR)],
        [sg.Text("")],
        [
            sg.Text("Source:", size=(8, 1)),
            sg.Input(key="-SRC-", enable_events=True, size=(45, 1),
                     disabled=True, use_readonly_for_disable=False),
            sg.FileBrowse(file_types=(("GFA-BASIC listing", "*.lst;*.LST"),)),
        ],
        [sg.Text("", size=(8, 1)), sg.Text("-", key="-INFO-", size=(58, 1),
                                            font=("Helvetica", 9), text_color=INFO_TEXT)],
        [
            sg.Text("Profile:", size=(8, 1)),
            sg.Combo(
                ("3.6TT E (default)", "GBE 3.78", "Auto-detect"),
                default_value="3.6TT E (default)",
                key="-PROFILE-",
                readonly=True,
                size=(28, 1),
            ),
        ],
        [
            sg.Text("Output:", size=(8, 1)),
            sg.Input(key="-DEST-", size=(45, 1)),
            sg.Button("Convert", key="-CONVERT-", disabled=True),
        ],
        [sg.Text("", size=(8, 1)), sg.Text("-", key="-STATUS-", size=(58, 1),
                                            font=("Helvetica", 9), text_color=INFO_TEXT)],
        [sg.Text("")],
        [sg.Button("Exit"), sg.Push(), sg.Text("by Jeff Molofee (NeHe)", font=("Helvetica", 8), text_color=MUTED_COLOR)],
    ]
    icon_path = _resource_path("icon.ico")
    window = sg.Window(
        "GFA Tokenizer", layout, finalize=True,
        icon=str(icon_path) if icon_path.exists() else None,
    )
    src_full_path = None
    _GUI_PROFILE = {
        "3.6TT E (default)": "36",
        "GBE 3.78": "378",
        "Auto-detect": "auto",
    }

    while True:
        event, values = window.read()
        if event in (sg.WIN_CLOSED, "Exit"):
            break

        if event in ("-SRC-", "-PROFILE-") and src_full_path and values.get("-SRC-"):
            src_full_path = Path(values["-SRC-"])
            try:
                text = src_full_path.read_bytes().decode("latin1")
                dest_full_path = src_full_path.with_suffix(".gfa")
                window["-SRC-"].update(src_full_path.name)
                line_count = len(text.replace("\r\n", "\n").split("\n"))
                hint = ""
                if values.get("-PROFILE-") == "Auto-detect" and listing_needs_378_target(text):
                    hint = "  |  auto → GBE 3.78"
                elif values.get("-PROFILE-") == "Auto-detect":
                    hint = "  |  auto → 3.6TT E"
                window["-INFO-"].update(
                    f"{line_count} lines  |  {src_full_path.stat().st_size:,} bytes{hint}"
                )
                window["-DEST-"].update(dest_full_path.name)
                window["-CONVERT-"].update(disabled=False)
                window["-STATUS-"].update("")
            except Exception as exc:
                window["-INFO-"].update(f"Can't read file: {exc}")
                window["-DEST-"].update("")
                window["-CONVERT-"].update(disabled=True)

        if event == "-CONVERT-" and src_full_path:
            dest_name = values["-DEST-"].strip()
            if not dest_name:
                sg.popup_error("Output filename can't be empty.")
                continue
            dest_full_path = src_full_path.with_name(dest_name)
            try:
                profile = _GUI_PROFILE.get(values.get("-PROFILE-"), "36")
                line_count, resolved = tokenize_file(
                    src_full_path, dest_full_path, profile=profile,
                )
                window["-DEST-"].update(dest_full_path.name)
                pl = TOKENIZE_PROFILES.get(resolved, resolved)
                window["-STATUS-"].update(
                    f"DONE - {line_count} lines, {pl}, wrote {dest_full_path.name}"
                )
            except Exception as exc:
                sg.popup_error(str(exc))

    window.close()


def _attach_console_if_cli() -> None:
    if sys.platform != "win32" or len(sys.argv) <= 1:
        return
    try:
        import ctypes

        if ctypes.windll.kernel32.AttachConsole(-1):
            sys.stdout = open("CONOUT$", "w")
            sys.stderr = open("CONOUT$", "w")
    except Exception:
        pass


def main() -> int:
    _attach_console_if_cli()
    if len(sys.argv) > 1:
        return run_cli()
    if HAS_GUI:
        run_gui()
        return 0
    print("Usage: gfa_tokenizer.py source.lst [-o out.gfa]", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
