"""Editor-shaped state for pure-Python tokenization (3.78 merge/save semantics).

Mirrors the fields the real tokenizer reads from `a6` over a whole listing — see
docs/EDITOR_REVERSE_ENGINEERING.md and docs/SCRIPT_VM_378.md.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from gfa_tokenizer import IdentPool


@dataclass
class EditorContext:
    pool: IdentPool
    declared_arrays: frozenset[str] = frozenset()
    declared_deffn: frozenset[str] = frozenset()
    for_stack: list[int] = field(default_factory=list)
    select_stack: list[bool] = field(default_factory=list)
    # Formal names for DEFFN body (each formal encodes as pool index 0 in 3.78)
    deffn_formals: frozenset[str] = frozenset()
    decl_params: bool = False
    call_arg_mode: bool = False
    stmt_args_mode: bool = False

    def pool_index_for(self, type_: int, name: str) -> int:
        idx = self.pool.get_or_add(type_, name)
        if self.decl_params or name.lower() in self.deffn_formals:
            return 0
        return idx
