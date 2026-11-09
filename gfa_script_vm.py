"""Port of GBE 3.78 grammar script runner (text offset 0x4D1A0).

See docs/SCRIPT_VM_378.md. Helpers invoked from the dispatch table at 0x4CEDA
are added incrementally as they are reverse-engineered.
"""
from __future__ import annotations

from typing import Callable

from gfa_tokenizer import GfaTokenizeError, push16


class ScriptVM:
    """Interpreter for handler bytecode streams (a2 in the 68K runner).

    d7 in the 68000 original is a success flag; this port raises on failure.
    """

    def __init__(
        self,
        *,
        emit_expr_token: Callable[[int, bytearray], None] | None = None,
        helpers: dict[int, Callable[["ScriptVM", int, bytearray], None]] | None = None,
    ) -> None:
        self._emit_expr = emit_expr_token or self._default_emit_expr
        self._helpers = helpers or {}

    def run(self, script: bytes, out: bytearray) -> None:
        pos = 0
        while pos < len(script):
            d0 = script[pos]
            pos += 1
            if d0 > 0xF0:
                raise GfaTokenizeError(f"script byte {d0:#x} at {pos - 1:#x}")
            if 0xD0 <= d0 <= 0xD6:
                if pos >= len(script):
                    raise GfaTokenizeError("truncated 2-byte expression token in script")
                code = (d0 << 8) | script[pos]
                pos += 1
                self._emit_expr(code, out)
                continue
            d0 = (d0 + 2) & 0xFF
            if d0 == 0:
                if pos >= len(script):
                    break
                out.append(script[pos])
                pos += 1
                continue
            if d0 < 0:
                raise GfaTokenizeError(f"unsupported script opcode at {pos - 1:#x}")
            if pos + 2 > len(script):
                raise GfaTokenizeError("truncated helper dispatch in script")
            arg = (script[pos] << 8) | script[pos + 1]
            pos += 2
            helper = self._helpers.get(d0)
            if helper is None:
                raise GfaTokenizeError(f"unported script helper {d0} (arg {arg:#x})")
            helper(self, arg, out)

    @staticmethod
    def _default_emit_expr(code: int, out: bytearray) -> None:
        if code > 0xFF:
            out.append(code >> 8)
        out.append(code & 0xFF)


def write_lcp(out: bytearray, lcp: int) -> None:
    push16(out, lcp)
