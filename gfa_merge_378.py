"""Python model of GBE 3.78 'merge one line' (text offset 0x46CB4 → 0x4D018).

This is the spine Merge ASCII uses: tokenize with full editor context, append to
listing.

``target`` defaults to ``"36"``; pass ``target="378"`` only when merging GBE 3.78
sources or running ``--ed378`` oracles.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from gfa_editor_context import EditorContext
from gfa_tokenizer import (
    GfaTokenizeError,
    IdentPool,
    _DEFFN_DECL_RE,
    _DIM_LINE_RE,
    _call_arg_count,
    encode_line,
    fixup_encoded_line,
    push16,
    set_tokenize_target,
)

_PROC_LINE_RE = re.compile(
    r"^\s*>?\s*(?:PROCEDURE|FUNCTION)\s+([A-Za-z0-9_][A-Za-z0-9_.]*)",
    re.IGNORECASE,
)


@dataclass
class MergeState:
    """Subset of editor `a6` fields needed across merged lines."""

    ctx: EditorContext
    listing: bytearray = field(default_factory=bytearray)
    line_number: int = 0
    declared_arrays: set[str] = field(default_factory=set)
    declared_deffn: set[str] = field(default_factory=set)
    for_stack: list[int] = field(default_factory=list)
    select_stack: list[bool] = field(default_factory=list)

    def append_line_tokens(self, content: bytes) -> None:
        """Mirror post-0x4D018 append (size word + payload), cf. 0x46CF0 area."""
        push16(self.listing, len(content) + 2)
        self.listing += content

    def sync_ctx_declarations(self) -> None:
        self.ctx.declared_arrays = frozenset(self.declared_arrays)
        self.ctx.declared_deffn = frozenset(self.declared_deffn)


def _note_declaration_line(line: str, state: MergeState) -> None:
    """Update merge context after a line tokenizes (mirrors incremental a6 growth)."""
    dim_m = _DIM_LINE_RE.match(line)
    if dim_m:
        dim_body = dim_m.group(1)
        from gfa_tokenizer import _ARRAY_DIMS, _split_top_level_commas
        import re

        for entry in _split_top_level_commas(dim_body):
            entry = entry.strip()
            bm = re.match(r"^([A-Za-z_][A-Za-z0-9_.]*)\(", entry)
            if not bm:
                continue
            key = bm.group(1).lower()
            state.declared_arrays.add(key)
            _ARRAY_DIMS[key] = _call_arg_count(entry, bm.end() - 1, len(entry))
    deffn_m = _DEFFN_DECL_RE.match(line)
    if deffn_m:
        state.declared_deffn.add(deffn_m.group(1).lower())
    proc_m = _PROC_LINE_RE.match(line)
    if proc_m:
        from gfa_tokenizer import _USER_PROC_NAMES

        _USER_PROC_NAMES.add(proc_m.group(1).lower())


def merge_encode_line(
    line: str,
    state: MergeState,
    *,
    target: str | None = None,
) -> bytes:
    """Tokenize one source line with merge stacks and declaration growth."""
    if target is not None:
        set_tokenize_target(target)
    state.sync_ctx_declarations()
    import gfa_tokenizer as _gt
    _gt._PROC_DECL_LINE = re.match(r'^\s*>?\s*(?:PROCEDURE|FUNCTION)\b', line, re.IGNORECASE) is not None
    try:
        content = encode_line(
            line,
            state.ctx.pool,
            state.declared_arrays,
            state.declared_deffn,
        )
    except GfaTokenizeError as exc:
        raise GfaTokenizeError(f"merge line {state.line_number + 1}: {exc}") from exc
    content = fixup_encoded_line(
        content,
        line,
        state.for_stack,
        state.select_stack,
    )
    _note_declaration_line(line, state)
    return content


def merge_tokenize_line(
    line: str,
    state: MergeState,
    *,
    target: str = "36",
) -> None:
    """Tokenize one source line and append to listing (Merge ASCII inner loop)."""
    stripped = line.strip()
    if not stripped:
        return
    state.line_number += 1
    content = merge_encode_line(line, state, target=target)
    state.append_line_tokens(content)


def merge_tokenize_text(
    text: str,
    *,
    target: str = "36",
    pool: IdentPool | None = None,
    declared_arrays: set[str] | None = None,
    declared_deffn: set[str] | None = None,
) -> tuple[MergeState, list[bytes]]:
    """Tokenize non-blank lines like Merge ASCII (listing + per-line bytes)."""
    cut = text.find("\x1a")
    if cut != -1:
        text = text[:cut]
    norm = text.replace("\r\n", "\n")
    lines = norm.split("\n")
    if norm.endswith("\n"):
        lines.pop()
    state = new_merge_state(
        pool,
        declared_arrays=declared_arrays,
        declared_deffn=declared_deffn,
    )
    encoded: list[bytes] = []
    for line in lines:
        if not line.strip():
            continue
        state.line_number += 1
        content = merge_encode_line(line, state, target=target)
        encoded.append(content)
        state.append_line_tokens(content)
    return state, encoded


def new_merge_state(
    pool: IdentPool | None = None,
    *,
    declared_arrays: set[str] | None = None,
    declared_deffn: set[str] | None = None,
) -> MergeState:
    pool = pool or IdentPool()
    da = set(declared_arrays or ())
    dd = set(declared_deffn or ())
    ctx = EditorContext(
        pool=pool,
        declared_arrays=frozenset(da),
        declared_deffn=frozenset(dd),
    )
    return MergeState(ctx=ctx, declared_arrays=da, declared_deffn=dd)
