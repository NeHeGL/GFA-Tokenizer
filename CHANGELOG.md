# What's new

## Unreleased

- **`--target 307`:** writes file-format version 3, the only format the standalone GFA 3.07E compiler reads. The token bytes are the 3.6TT E ones; five programs recovered from 3.07E binaries compile with the real 3.07E compiler from the version-3 output.

## 1.6.0

### Accuracy
- **Checked against what the real editors save.** 11 programs (about 12,000 lines) imported with Merge in both GFA-BASIC 3.60TT E and GBE 3.78 are structurally identical to what the editors saved. The only differences are uninitialised padding bytes and the editors' own in-memory partner-line pointers, which a listing cannot carry. The GFA Detokenizer reproduces all 22 editor-written listings exactly.
- **Real-file check across the whole corpus:** 1,392 real `.gfa` files (2.57 million lines) are converted to a listing and back, each with the target the tool picks for that file. 0.10% of lines differ from the saved file (0.02% leaving out two very large decompiler-generated programs). This compares against files saved earlier, so it is not an error rate: what remains is mostly state the listing cannot hold (leftover memory bytes, the order a program was typed in, a `DEF` that was active while a name was typed), two large programs that contain bytes the real editor does not write, and a few files the editors themselves repair on load.
- The real-file comparison now also covers about 1,280 unique editor-saved programs, plus programs rebuilt with the real 3.6TT compiler, where several large programs (the MULTI series) rebuild to a `.PRG` byte-identical to the original build.

### 3.60TT E import (found by running the real editor's Merge and Save on whole programs)
- **Whole-file check with the real editor:** the real 3.60TT E editor's own Merge and Save were run under emulation on 1,258 real programs (1.73 million lines). The files this tool writes are identical to the editor's for all of them, apart from the cursor position and unused padding bytes.
- **Lines the editor refuses are refused here too** (the editor stores them as comments). New `--reject-as-comment` stores them as comments as the editor does and lists them; without it they stop the run with an error, as before. Refused: malformed expressions (unbalanced or empty parentheses, `)(`, brackets, a dangling operator or comma), array subscripts that are strings or carry `L:`/`W:`/`B:`, assignments and comparisons of the wrong type (`v$=cosadd(213)`, `x%=a$`), a keyword statement whose arguments fit no form (`FILL 176`, `ALERT` with four arguments), a pointer prefix in a procedure call or in an argument that takes none, a whole array where the statement takes none, `C:name` without an argument list, and `NAME%` or `NAME!` after a value keyword such as `ERR` or `FATAL`.
- **Keyword functions whose arguments fit no form the editor knows** (`form_alert(1,addr%)`, `wind_find(1)`, `MID$(a$)`, `EXEC(0)`) are read as array elements, as the editor does. The accepted forms of every keyword come from asking the real editor (`gfa_signatures_36.json`, built by a local-only probe).
- **File-name statements** (`LOAD`, `SAVE`, `LIST`, `KILL`, `CHAIN`, `RUN`, `FILES`, `DIR`, ...) take the rest of the line as text unless it is a string expression, including when it ends in `:` (`load_abort:` is `LOAD "_abort:"`); `OPEN` does the same for its mode and file name.
- Number literals: a leading `%` is binary (`%101`), a lone `%`, `&` or `&H` is zero, `&B101` is hexadecimal without the `H`; a bare prefix may not be followed by an operator and a number may not be followed by a variable sigil.
- Comparison chains follow the editor (`a$<>""<>0`, `n<=s$="4"`); a `!` directly after `ERR`, `FATAL` and the other value keywords is a comment; an apostrophe is a separator only in `PRINT`/`LPRINT`; a NUL byte ends a line; `EOF(1)`, `LOC(n%)` and `LOF(n%+1)` without `#` are the channel functions; `EOF(#-1)` takes a signed number.
- The variable-storage size in the file header rounds the boolean (`!`) group and the byte (`|`) group up to an even size separately; a program with both used to be 2 bytes short.
- Trailing blanks are cut from every line on import, as the editor's Merge does; a comment no longer keeps them.

### Both editors (3.60TT E and 3.78)
- `DEFxxx` applies sequentially, as in the editor; a blank line becomes an empty comment in 3.78 and is dropped in 3.60.
- `ON ERROR name`, `ON BREAK name`, `EVERY n name` and `AFTER n name` mean `... GOSUB name`; `RESUME <number>` is a label reference; string arguments of `CALL addr(...)` are encoded as the editors do.
- An assignment to an element of an array the listing never `DIM`s (`q(u,0)=1`) is an array assignment, as in both editors. It used to be rejected as an unrecognised statement.
- `NEXT` follows its `FOR`'s `STEP`/`DOWNTO` variant; `CASE` strings, `SELECT` on strings, `FORM INPUT`, `OPTION BASE`, `INLINE var,&Hlen`, `OUT (chan),...` and many argument-shape and number-literal rules now match the editors. In total this release brings hundreds of thousands more real lines to an exact match, with none getting worse.
- A statement keyword written directly against an identifier is split as the editors do (`readstr` reads as `READ str`); a file's own `PROCEDURE` of that name stays a call.
- Blank lines in the `.LST` are dropped, as the editor's loader does.
- `TRON #ch` (trace output to a channel) is tokenized as the editors do; it used to be refused.
- Every statement keyword, tried with 27 argument shapes in both real editors, now tokenizes exactly as the editor does (0 differences in 1,795 lines for 3.78 and 1,385 for 3.60). Forms the editors read as another statement are read the same way: `ELSE x` is `ELSE IF x`; `LINE a$` is `LINE INPUT a$`; `NAME "s"` / `NAME a,b` are `NAME "s" AS ""` / `NAME a AS b`; `OPENW 1 "s"` is `OPEN "W",#1,"s"`; `FILESELECT x` is `FILES "ELECT" TO x`; `CALL (a%)` calls a procedure named CALL. Text arguments that are not strings are quoted (`SETTIME 1,2`, `DIR a$,b%`, `DUMP a%,b%`). A procedure name may start with a digit and drop a `#` (`ON ERROR 1`, `TRON 1.5`, `ON a GOSUB x#,y#`); `ON ERROR OFF` / `ON BREAK OFF` name a procedure OFF; `ON ERROR 1,2` / `ON MENU 1,2` are `ON var GOSUB 1,2`; `ON MENU GOSUB` / `ON MENU BUTTON -1` without a procedure name are the `ON MENU t` timer form.

### GBE 3.78
- `name.field&` outside a `VRC_COPY` record is an ordinary dotted variable (it used to be cut to `name`). `SUBPTR(` with a non-name argument reads as an array name, and `SET.*` statements take their plain argument forms.
- About 900 more functions, array-style entries and constants from the 3.78 editor's expression table, and 161 more statement keywords, tokenize with the editor's own codes. In older programs, a same-spelled variable, array or `PROCEDURE` keeps winning over a 3.78-only name, so older sources are unaffected.
- Decimal float literals use the 3.78 editor's own conversion. It is not a correctly rounded conversion, so about a quarter of literals differ in the last mantissa bits from a plain double (`76.2`, `0.9`, `59.12`, ...); this now matches the editor exactly.
- New 3.78 tokens such as `NULL` and `EXEC(...)` with `cmdline$` are encoded as the editor does.

### Fixes
- **A comparison that starts with a function call** (`IF XBIOS(4)=0`, `WHILE FRE(0)>1`) was written with the assignment-only `)=` token, which crashed the real 3.6TT compiler. It now uses the editor's separate tokens.
- **Procedure calls with string arguments** (`proc(a$)`, `@name(".GFA",f$)`) were written with the plain `(` and `,` codes, which made the real compiler report `Parameter should be string`. Fixed.
- **Float zero** (`IF a&=0`, `RETURN 0`, `x#=0`) is the editor's one-byte token instead of a nine-byte packed float.
- **Number literals are word-aligned exactly like the editor** (integers as `c9` plus filler at even offsets, plain `c8` at odd ones; packed floats likewise).
- **String results of function calls and array elements** keep their string type after the closing bracket (`STR$(ERR)+" x"`, `a$(i)+b$`).
- Function opcodes are chosen by argument count or type as the editor does (`LEFT$`, `RIGHT$`, `MID$`, `INSTR`, `RINSTR`, `HEX$`, `OCT$`, `BIN$`, `ROUND`, `INPUT$`, `STR$`, `STRING$`).
- `PRINT AT(..)`, `TAB(..)` and `SPC(..)` no longer get a numeric-item marker.
- A file may `DIM` an array that shares its name with a built-in function (`DIM mul(10)` next to `MUL(a,b)`); the call is the function when its argument count differs from the array's dimensions.
- Alternate keyword spellings the real editor accepts (`ENDWHILE`, `ENDDO`, `SWITCH`/`ENDSWITCH`/`OTHERWISE`, `ENDPROC`/`ENDSUB`, `DEFSNG`/`DEFDBL`) produce the same bytes as the canonical keyword.
- New assignment targets: `OB_SPEC(tree,obj)=value`, `ADDRIN(n)=value`, `ADDROUT(n)=value`.
- The file header's variable-storage hint now matches the editor for byte and boolean variable groups, and the trailing-storage size matches real saves.
- Negative constants in integer-argument slots (`MALLOC(-1)`, `L:-1`) and hex/octal/binary literals after an operator use the editor's forms; `-(...)` is the unary-minus token.

### Command line and GUI
- **Target profile:** `--target 36|378|auto` and a profile picker in the window. The default is 3.6TT E; `auto` picks 3.78 when statements that only exist in GBE appear in the listing.
- **`--var-order FILE`** also accepts `label:NAME`, `proc:NAME`, `func:NAME` and `func$:NAME` lines, and the GFA Detokenizer writes such a file with `--var-order-out`. A listing only holds first-use order; carrying the original order over rebuilds the exact same variable table.
- **`--inline-dir DIR`** embeds `INLINE` machine code: the Nth `INLINE` statement takes its bytes from `DIR/code_NNN.inl`.
- **Listing lint:** `--strict` and `--lint-only` check a listing for unknown calls, unbalanced blocks, leftover decompiler stubs and bare expressions before it is tokenized.
