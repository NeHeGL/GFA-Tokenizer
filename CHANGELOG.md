# What's new

## Unreleased

- `SELECT` on a string expression uses the string-select lcp, and `CASE "text"` inside it uses the editor's `c7` string form.
- **Milestone:** MV2N, MV2P, MV2Q, MV2R and MV2S tokenize and compile (3.6TT, `$S& $S< $F<`) to a `.PRG` byte-identical to the one built from the editor-saved `.GFA`.
- **3.78 functions and constants:** about 900 more function, array-style and constant entries from the 3.78 editor's expression table (`OB_SELECTED(`, `PIXEL16(`, `BFIND(`, `LCASE$(`, `GETREZ()`, `V_*`, `VQ_*`, `F*` GEMDOS/MiNT calls, ...) tokenize with the editor's one- and two-byte codes (`gfa_378_tables.py`). In older programs, a same-spelled variable, DIM'd array or PROCEDURE keeps winning over a 3.78-only name.
- **Found by round-tripping real programs through the 3.6TT compiler:** unary `*` (address-of, `PEEK(*a$+5)`) is the `d0 bd` token with a numeric result; a float variable assigned a literal (`x#=0`, `x!=5`) and `RETURN <literal>` store floats (`x#=0` is the one-byte zero); a literal that starts an expression and is followed by an operator (`11-1`, `5+x%`, `&H4C+x%`) is a float; `PRINT #ch,...` has its own lcp; `> FUNCTION` names use the byte-sized index. About 56,000 more real lines now match the editor's bytes, none got worse.
- `tools/`: run the 3.78 editor's own tokenizer under emulation (`ed378.py`), compare against it (`oracle_cmp.py`, `oracle_roundtrip.py`) and round-trip real programs through the 3.6TT compiler (`roundtrip_compile.py`).
- More editor rules found by round-tripping real programs and asking the 3.78 editor's own tokenizer: `FN name` references the function-name group (DEFFN or FUNCTION) and takes procedure-call arguments; expression-level `@name(...)` calls use the string-first `(`/`,` tokens; `arr()` passed to a procedure is the `0x33` token; `RETURN` of a string uses its own lcp; `VDISYS`/`GEMSYS` pick their lcp by argument count; `V:` yields a number; negative constants in `XBIOS`/`GEMDOS`/`BIOS` arguments are plain integers; `NEXT` follows its `FOR`'s variant (`STEP`/`DOWNTO`); `CASE` strings of up to 4 characters use the 4-byte form; `ROUND(x,n)` keeps `n` an integer; a hex literal inside `{ }` is a float; a keyword directly followed by `(` is a procedure call, as in the editor. About 100,000 more real lines now match the editor's bytes, none got worse.
- **`--inline-dir DIR`:** embeds INLINE machine code. The Nth INLINE statement takes its bytes from `DIR/code_NNN.inl`; a missing file keeps the zero fill, a length mismatch is an error.
- **3.78 statement keywords:** 161 additional commands from the GBE 3.78 keyword table (`BEEP`, `SET.SXYWH`, `PIXEL16`, `MEMCPY`, `RGB_INVERT`, ...) tokenize as plain `keyword args` statements. A name the file defines as its own `PROCEDURE` stays a procedure call, so older programs are unaffected.
- Header `sep[36]`/`sep[37]` (variable storage hint) now matches the editor for BYTE and BOOL variable groups.
- INLINE lines now match the editor's layout (var, `,`, length as an integer literal, sentinel, zero-filled buffer); the machine code is loaded at run time by the BLOAD that follows.
- Blank lines in the .LST are dropped, as the editor's loader does (file line counts now match).
- Negative constants in integer-argument slots (`MALLOC(-1)`, `L:-1`) are plain integer literals.
- Hex/octal/binary literals after an operator or comparison use the packed-float forms (`db`/`dc` etc.), including signed-negative hex.
- `-(...)` is the unary-minus token; `\` and `^` operands keep float literals.
Verified against ~1,280 unique real editor-saved `.gfa` files (the tokenizer's output for each line is compared byte-for-byte with what the real editor saved) and against the real 3.6TT compiler.

- **Alternate keyword spellings the real editor accepts:** `ENDWHILE`, `ENDDO`, `SWITCH` / `ENDSWITCH` / `OTHERWISE`, `ENDPROC` / `ENDSUB`, `DEFSNG` / `DEFDBL`. They produce byte-identical output to the canonical keyword.
- **New assignment targets:** `OB_SPEC(tree,obj)=value`, `ADDRIN(n)=value`, `ADDROUT(n)=value`.
- **Function opcodes now chosen like the editor:** `HEX$(`, `OCT$(`, `BIN$(`, `ROUND(`, `INPUT$(` and `STR$(` select their opcode by argument count; `STRING$(` by the type of its second argument (string variables and functions, not only literals).
- **Known limitations resolved:** the four bytes after the lcp on `IF`/`FOR`/`NEXT`/`WHILE` headers are stale in-memory partner-line addresses the editor rebuilds on load (zero-fill is correct); the duplicate-opcode list (`MIN(`, `MAX(`, `AT(`, ...) is settled, since the editor's own table holds a single code for each.
- **Fixed: a comparison that starts with a function call** (`IF XBIOS(4)=0`, `IF MENU(1)=40`, `WHILE FRE(0)>1`...) used the assignment-only combined `)=` token, which crashed the real 3.6TT compiler. The editor writes `)` then `=` in an expression; `INSERT arr(i)=value` keeps the combined token. 6,296 more real lines now match the editor exactly, none got worse.
- **Fixed: procedure calls with string arguments** (`proc(a$)`, `@name(".GFA",f$)`). The editor writes `(` as `9d` when the first argument is a string and `,` as `9c` when the next argument is a string; we wrote the plain codes, which made the real compiler report `Parameter should be string`. 19,051 more real lines now match exactly, none worse.
- **Fixed: float zero** (`IF a&=0`, `RETURN 0`, `x#=0`, `a+0`) is now the editor's one-byte `0` token instead of a 9-byte packed float. 66,568 more real lines now match exactly, none worse.
- **Number literals are now word-aligned exactly like the editor.** The editor places every 4-byte integer and 8-byte packed-float payload on an even offset: an integer at an even offset is `c9`+filler, at an odd offset the plain `c8`; a packed float is `dd`+marker or `df` likewise. This replaces a pile of per-context guesses with the one rule that explains them. 264,039 more real lines now match exactly, none worse.
- **Fixed: string results of function calls and array elements** now keep their string type after the closing `)`/`}` (`STR$(ERR)+" x"`, `a$(i)+b$`, `CHAR{V:x$}+c$`). We used the numeric `+` and comparison opcodes there; the editor uses the string ones. 20,982 more real lines now match exactly, none worse.
- **Opcode families chosen by argument count like the editor:** `LEFT$(`/`RIGHT$(` (1 arg vs 2), `MID$(` (2 vs 3), `INSTR(`/`RINSTR(` (3-argument form depends on whether the first argument is a string). 6,341 more real lines match exactly, none worse.
- **Fixed: `PRINT AT(..)`, `TAB(..)`, `SPC(..)`** no longer get the numeric-item marker byte the editor only writes before value items. 3,629 more real lines match exactly, none worse.
- Net effect on the real-file comparison: 891 lines that previously differed from the editor now match exactly, with no line getting worse.

## Planned

- Full GFA-BASIC 3.78 (GBE) command set: 273 additional commands, same token format.
