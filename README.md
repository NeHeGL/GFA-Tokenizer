# GFA Tokenizer for PC

**Runs on Windows, Linux and macOS.** The release download is for Windows; on Linux and macOS, build from source with `build_linux.sh` or `build_mac.sh`. macOS is untested.

## Easy setup (from the source code)

Download the source (**Code**, then **Download ZIP**) and unzip it. Then:

- **Windows:** double-click `setup.bat`.
- **Linux and macOS:** run `sh setup.sh`.

A small window offers **Start app**, **Build single program**, **Add shortcuts** and **Install / repair**. It installs what is needed, and asks before installing Python or other tools.

![GFA Tokenizer](app_image.jpg)

**Direction: `.lst` -> `.gfa`** (readable source in, tokenized binary out). For the reverse direction (`.gfa` -> `.lst`), see the companion [GFA Detokenizer](https://github.com/NeHeGL/GFA-Detokenizer) project.

Converts readable GFA-BASIC `.lst` source listings into the tokenized `.gfa` binary format the Atari ST GFA-BASIC editor loads and saves. Produced files can be loaded into the real GFA-BASIC editor and compiled with the real compiler.

## What's New

### v2.0.0

- **Added:** build scripts for Linux (`build_linux.sh`) and macOS (`build_mac.sh`). Windows is tested most; macOS is untested. The download is for Windows.
- The Windows build script is now `build_windows.bat` (was `build.bat`).
- No changes to the program itself on Windows.

## Which GFA-BASIC versions this targets

**This tool generates the GFA-BASIC 3.5+ token format only** (file-format version 4, the one the 3.6TT/3.6TE editor writes and the 3.78 editor keeps). It does not write the older 3.0x/3.07E token dialect.

**Planned:** a separate **`v3-07e` output profile** (file-format version 3 token dialect) for rebuilding 3.07E-era (file-format version 3) programs. That is a dedicated encoder path (integer vs REAL literal tokens, header layout), not a version-byte tweak on version 4 output.

GFA-BASIC 3.78 (GBE) is a superset of 3.6: its extra statement commands and its extra functions/constants (`gfa_378_tables.py`, read from the 3.78 editor's own tables) tokenize with the editor's codes. Only a few of the new commands appear in real saved files to check against, so their argument shapes follow the plain `keyword args` layout; a file's own variable, array or PROCEDURE with the same name as a 3.78-only word keeps winning.

`--inline-dir DIR` embeds `INLINE` machine code: the Nth `INLINE` statement takes its bytes from `DIR/code_NNN.inl`. Without it the buffer is zero-filled, as the editor does when it loads a listing.

Checked against a real GFA-BASIC 3.07E setup (2026-11-04):

- The 3.07E **editor** loads our output and re-saves it in its own version-3 format (it rebuilds its identifier table from the text, so a seeded `--var-order` table does not survive).
- Changing the header's version byte to 3 does **not** make the file a 3.07E file: the 3.07E editor then crashes ("3 bombs - address error") and the 3.07E standalone **compiler** (`MENU.PRG` / `GFA_BCOM.PRG`) also bombs, because the token bytes are still the 3.5+ dialect (for example `0` is stored as a REAL constant, where the 3.07E editor stores a compact integer token).
- So for a 3.07E compile, load the `.lst` in the 3.07E editor (or MERGE it) and save from there; do not feed this tool's `.gfa` straight to the 3.07E compiler.

`--var-order FILE` pre-seeds the per-type identifier lists in a chosen order (the compiler hands out variable slots by that order). It only has an effect where the editor or compiler reads the stored table as is, which excludes the 3.07E editor.

## Status and support level

- **GFA-BASIC 3.60TT E and earlier (3.5x / 3.6): improved accuracy.** This is the tested, default target. Output is checked line by line against the real 3.60TT E editor's own tokenizer (run under CPU emulation) and against real editor-saved `.gfa` files. Measured on 300 real files saved by the editor, converting each to a listing and back: the previous release of this tool reproduced the editor's tokens exactly for 19 files, differed on 18% of lines, and failed outright on 17 files (for example on `INLINE`, `VRC_COPY` and several statement forms); this version reproduces them exactly for 291 files, differs on 0.13% of lines, and fails on 1 (a damaged file). Compared with the whole corpus of 1,392 real saved files (2.57 million lines), each converted to a listing and back with the target the tool itself picks for that file, 0.10% of lines differ from the saved file (0.02% leaving out two very large decompiler-generated programs). This is not an error rate: a saved file also records how it was edited (which `DEF` was active when a name was typed, a `RESUME` flag, a line feed typed inside a string), which a listing cannot carry, and the two large programs contain bytes the real editor does not write. The line-by-line checks above, where the editor and this tool are given the same line, match. The files that cannot be read are 1.x/2.x-format, truncated or damaged. The strongest check runs the real 3.60TT E editor's own Merge and Save (under CPU emulation, with no keyboard or GUI) on a listing and compares the file it writes with the file this tool writes: all 1,258 comparable real programs (1.73 million lines, including programs of 28,000 lines) come out identical, apart from the cursor position and unused padding bytes that hold leftover editor memory. The 3.78 editor has not been run this way yet.
- **GBE 3.78 support.** The 3.78 additions (new statements, functions, constants, and the 3.78 tokenization rules) follow the 3.78 editor's own routines. Checked line by line against the 3.78 editor's tokenizer under emulation (about 8,000 case lines, run for both editors), and against eleven real programs (about 12,000 lines) imported with the 3.78 editor's Merge and saved: the tokens are identical apart from uninitialised pad bytes and the editor's in-memory partner-line pointers. Every statement keyword, tried with 27 argument shapes each, tokenizes exactly as the real editor does, including the odd forms the editors read as another statement (`ELSE x` as `ELSE IF x`, `ON ERROR 1` as a call of a procedure named 1): 0 differences in 1,795 lines with the 3.78 editor and 1,385 lines with the 3.60TT E editor. It has had less real-world use than 3.6, so please report any difference you find.
- **One dialect per file, never mixed.** A listing is tokenized as 3.60TT E unless it uses syntax that only exists in 3.78 (auto-detected; force one with `--target 36` or `--target 378`). A 3.60 listing never receives 3.78 tokens, and a 3.78 listing is handled entirely by the 3.78 rules.
- **Not byte-identical to the editor, by design:** editor session state a listing cannot carry (cut buffer, run-time storage size, stale partner-line pointers in headers and the unused padding bytes). Valid listings are the target. A line the editor cannot tokenize is stored by the editor as a comment; this tool stops with an error by default, and `--reject-as-comment` stores such a line as a comment exactly as the editor does (each one is listed on stderr).
- **Known gaps:** a string argument to `CALL a%(b$)` and a numeric fourth argument to `ATEXT` differ from the editor; files saved by older editor builds or by other tools can differ; name-stripped or damaged `.gfa` files cannot be round-tripped.

**This is a work in progress.** If you run into any problem, please let me know through the GitHub issue tracker and include as much detail as you can: the `listing (`.lst`) and the `.gfa` the editor produced`, the exact steps you took, what you expected to happen, what actually happened (error messages or screenshots help), and which editor and version you were using (GFA-BASIC 3.60TT E or GBE 3.78). The more detail, the faster I can reproduce and fix it.

## Requirements

- Python 3.10+
- Optional: PySimpleGUI (`pip install PySimpleGUI`) — enables GUI mode

## Usage

**Windows:** double-click `setup.bat` and press **Start app**. **Linux and macOS:** `sh setup.sh`.

**GUI:** run with no arguments. Source is Browse-only (pick a `.lst` file). Output defaults to the same name with a `.gfa` extension in the same folder as the source, and is freely editable before you click Convert.

**Manual (any platform):**

```
python gfa_tokenizer.py source.lst
python gfa_tokenizer.py source.lst -o output.gfa
```

## Building a standalone .exe

`build_windows.bat` builds `dist\GFA Tokenizer.exe` via PyInstaller (no console window, custom icon).

## How It Works

1. Writes the fixed 164-byte header: a 38-entry pointer table (`sep[]`) giving the byte bounds of the identifier pool and the program listing.
2. Scans each source line, building the 16-group identifier pool (one group per variable/array/label/procedure sigil) as new names are discovered, in first-use order.
3. Encodes each line into `[lcp keyword code][statement-specific header bytes][token-stream bytes]`, using the same keyword/operator tables the companion Detokenizer uses (`gfa_token_tables.json`, from [gfalist](https://codeberg.org/kollo/gfalist) by Peter Backes, GPL-2.0).
4. Indentation in the source `.lst` is informational only and is not written anywhere — the tokenized format never stores it; the real editor re-derives display indentation purely from each line's `lcp` code when it loads the file.

## Verification

Every construct this tool supports has been confirmed against the real GFA-BASIC editor and compiler running under emulation (Hatari) — not just round-tripped through this project's own tokenizer/detokenizer pair, which is more lenient than the real editor about some byte-level details. All **423 real GFA-BASIC 3.x statement keywords** have a confirmed working encoding. The full verification corpus (an independent compiler's own bundled test archive plus hand-curated edge cases, ~5,900 lines) round-trips byte-for-byte clean. The verification harness (which runs the real editor under emulation) and that corpus are kept private and are not part of this repository.

## Supported Constructs

- Scalar assignment (`x%=5`, `y$="text"`, all six sigils: `#` `$` `%` `!` `&` `|`, with or without an explicit `LET`) — the suffix is optional (`rez=XBIOS(4)` is a plain type-0 float, same as `rez#=XBIOS(4)`, matching Float being the documented default type) — and **array-element assignment** (`a%(i)=5`, index expression can be arbitrary), with a full expression on the right-hand side (arithmetic, comparisons, function/built-in calls, string literals, numbers in decimal/`&H`/`&O`/`&X`). Array-element *reads* work anywhere an expression is expected (e.g. `y%=a%(0)+3`).
- Every built-in function/operator in the keyword tables, including the ones whose names collide with the array-reference sigils (`STR$(`, `CHR$(`, `OCT$(`, `MID$(`, `SHL&(`, and the ~30 others like them) — these resolve as the built-in, not a same-named user array.
- `MID$(str$,pos,len)=value$`, the in-place substring-assignment statement form (distinct from `MID$(` used as a read-only function).
- `DIM`, `ARRAYFILL`.
- `IF`/`ENDIF`/`ELSE`/`ELSE IF`, `DO`/`LOOP`, `DO WHILE`/`LOOP UNTIL` and the other `DO`/`LOOP` compound forms, `WHILE`/`WEND`, `REPEAT`/`UNTIL`, `SELECT`/`CASE`/`DEFAULT`/`ENDSELECT`, `FOR`/`NEXT` (numeric/integer loop variable types, with or without an explicit `STEP`; loop variable's suffix is optional, same as scalar assignment above).
- `INC`/`DEC` and the `ADD`/`SUB`/`MUL`/`DIV` compound-assignment statements (`INC i%`, `ADD i%,5`, `INC a%(i)`) for both scalar and array-element targets (scalar forms' suffix is optional here too).
- `LOCAL`, comments (`'` and `REM`, both standalone and trailing `!`-comments — correctly distinguished from a `!` single-precision sigil like `a!=0`), blank lines, labels (`name:`), `$directive`/`.directive` metacommand lines (raw passthrough, e.g. `$m 1000000`, `.ifndef X`).
- Bare and `>`-prefixed `PROCEDURE name(args)` / `FUNCTION name(args)` declarations, `DEFFN name(args)=expr` (params are optional, matching the real `DEFFN func[(x1,x2,...)]=expression` syntax — `DEFFN name=expr` with no parens at all works too), bare `RETURN` / `RETURN value`, and procedure calls via `@name(args)` or bare `name(args)`.
- `*var%=expr`, the pre-3.0-era pointer-dereference write (writes through the address `var%` holds, per the manual's `ARRPTR()`/`*` operator).
- `GOTO`, `GOSUB` (including `AFTER`/`EVERY ... GOSUB`, bare `AFTER`/`EVERY STOP`/`CONT`, and every `ON ERROR`/`ON BREAK`/`ON MENU ... GOSUB` event-trap form), `ON`, `RESTORE`, `READ`, `DATA`, `END`, `STOP`, `CONT`, `SWAP`, `ERASE`, `CLR`, `INPUT`, `LINE INPUT`, `POKE`/`DPOKE`/`LPOKE`/`SPOKE`, `BYTE{`/`WORD{`/`CARD{`/`LONG{`/`INT{`/`CHAR{`/`FLOAT{`/`DOUBLE{`/`SINGLE{`/`{` memory-write statements, `OPEN`/`CLOSE`, `OUT`/`OUT&`/`OUT%`, `SEEK`/`RELSEEK`, `BSAVE`/`BLOAD`, `BPUT`/`BGET`, `BMOVE`, `RESERVE`, `INLINE addr%,length`, `DELETE`, `CLS`, `PRINT`/`LPRINT` (including `PRINT`/`LPRINT USING fmt,item...`), `HARDCOPY`, `DUMP`, `CHAIN`, `~`-prefixed direct calls (`~EVNT_TIMER(1)`, `~GEMDOS(...)`), the full graphics/window/object-tree/mouse-keyboard/file command set (`BOX`, `CIRCLE`, `OPENW`, `OB_STATE`, `KEYGET`, `LOF(#`, and the rest), the 8 built-in VDI/AES parameter-block pseudo-arrays' own read and write forms (`CONTRL(0)`/`CONTRL(0)=101` and the `INTIN`/`INTOUT`/`PTSIN`/`PTSOUT`/`GCONTRL`/`GINTIN`/`GINTOUT` siblings), and GEMDOS/XBIOS/BIOS `L:`/`W:` size-cast call arguments.
- Hex/octal/binary numeric literals (`&H1F`, `&O17`, `&X101`) preserve their original notation on round-trip, including values needing the top bit of a 32-bit word (e.g. `&HFFFFFFFF` round-trips correctly, matching the real compiler's own bytes).

## Also accepted

- The editor's alternate keyword spellings, which tokenize identically to the canonical form: `ENDWHILE`, `ENDDO`, `SWITCH`/`ENDSWITCH`/`OTHERWISE`, `ENDPROC`/`ENDSUB`, `DEFSNG`/`DEFDBL`.
- `OB_SPEC(tree,obj)=value`, `ADDRIN(n)=value`, `ADDROUT(n)=value` assignment forms.
- `HEX$(`, `OCT$(`, `BIN$(`, `ROUND(`, `INPUT$(`, `STR$(` pick their opcode by argument count and `STRING$(` by the second argument's type, as the real editor does (mined from real files).

## Known Limitations

- Target dialects: `36` (GFA-BASIC 3.60TT E) and `378` (GBE 3.78, a strict superset). A file is tokenized entirely by one dialect, chosen automatically from 3.78-only syntax. Run under emulation, the real editors' own tokenizer and detokenizer agree with this tool on 14,000+ line checks, and against 400 real editor-saved files 99.99% of lines match.
- What still differs is editor state a listing cannot carry (partner-line pointers, cut buffer, run-time storage size), files saved by older editor builds or other tools, name-stripped or damaged files, the editors' repairs of wrong-arity calls, and the channel number in `OPENW 1 "s"` (read as `OPEN "W",#1,"s"`), which the editors store as a floating-point value but list as plain `#1`, so it comes back as an integer.
- Multi-statement lines (`:`-separated) are not a GFA-BASIC 3.60TT E feature: the editor marks such a line `==>` as a syntax error, so this tool does not accept them either. Confirmed the same in the GBE 3.78 editor.
- Blank lines in the listing are dropped, as the editor's own loader drops them.
- A handful of statement-keyword variants have no confirmed real-source trigger yet (bare `OPENW`/`CLOSEW`/`CLEARW` without a `#` channel, `V~H=`/`_DATA=`'s rarer lcp variants, `RESUME`'s alternate forms) — the common form of each is fully supported.
- The AES/VDI/GEM system-call families (`WIND_*`, `OBJC_*`, `GRAF_*`, `MENU_*`, `RSRC_*`, `EVNT_*`, `FORM_*`, `SHEL_*`, `SCRP_*`, raw `GEMDOS`/`BIOS`/`XBIOS`) round-trip as generic function calls but haven't each been checked against a real compile for their specific argument shapes.
- The four bytes this format reserves after the lcp on `IF`/`FOR`/`NEXT`/`WHILE`/etc. headers are zero-filled. Measured across ~1,900 real editor-saved files: they are the editor's in-memory address of the matching partner line (e.g. a `WHILE` stores the address of its `WEND`, constant offset per file), so they are stale runtime pointers the editor must rebuild on load, not a navigation offset we could compute.
- A few identifier-pool reference sites (`PROCEDURE`/`FUNCTION` names, `@name(...)` calls, `INPUT`/`READ` variable lists) always emit the word-sized index form rather than the real editor's byte-sized form when the index is small enough — functionally correct either way, just not always byte-identical to real editor output.
- `EVERY`/`AFTER` with `STOP`/`CONT`, and the `ON ERROR`/`ON BREAK`/`EVERY`/`AFTER` forms without the word `GOSUB`, are byte-identical to both editors. `GETSIZE(` with its four arguments is byte-identical to both editors.
- The GFAPFT operator/keyword table lists a few display texts more than once (a third `=`, `AT(`, `ROUND(`, `MIN(`, `MAX(`, and others) where this tool's choice of which underlying opcode to emit isn't independently ground-truth-confirmed yet.

## Support

If you find this project useful, you can support my work on [Ko-fi](https://ko-fi.com/nehegl).

[![Support me on Ko-fi](https://ko-fi.com/img/githubbutton_sm.svg)](https://ko-fi.com/nehegl)

## Building on Linux and macOS

```bash
sh build_linux.sh   # Linux
sh build_mac.sh     # macOS
```

On Ubuntu, Debian and Mint the Linux scripts install the system packages they need (`sudo` asks for your password).

Needs Python 3.11+ with venv and tkinter (Debian/Ubuntu: `sudo apt install python3-venv python3-tk`). The program is written to `dist/`. Windows, Linux and macOS build files are included, but only Windows has been tested thoroughly. The release download is for Windows. On a Mac, get Python from Homebrew (`brew install python@3.12 python-tk@3.12`).
