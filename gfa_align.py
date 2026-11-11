"""The editors' line-finalizing alignment pass (GBE 3.78 text 0x4f684; GFA 3.6TT E has the same code).

Every numeric payload in a token line must start on an even address (a6+0x346 is even, so: an even offset from the lcp).
  integer literal  c8-like even opcode = opcode + 4 bytes;  odd opcode = opcode + filler byte + 4 bytes
  float literal    df = opcode + 8 bytes (no filler);   dd = opcode + filler + 8 bytes
  other pairs      even opcode = no filler,  odd opcode = filler
At the wrong parity the pass inserts a filler (a COPY of the payload's first byte: the editor shifts the buffer up one byte) and
makes the opcode the odd/dd one, or deletes the filler and makes it the even/df one. An already aligned token is left alone.
"""

REMARK_LCPS = (0xE4, 0xE6, 0xE8, 0xEA, 0x1FC, 0x336)
RAW_TEXT_LCPS = (456, 460, 464, 468, 1016)      # comments, DATA, directives: stored as raw text, never run through the pass      # raw-text statements: the pass returns at once


def align(content: bytes, start: int = 2) -> bytes:
    """content = lcp word + tokens (offset 0 = a6+0x346); start = offset of the first token (after any header words that
    exist in the stored form but not yet when the editor runs the pass). Returns the line the editor stores."""
    b = bytearray(content)
    if len(b) < 2:
        return bytes(b)
    lcp = (b[0] << 8) | b[1]
    if lcp in REMARK_LCPS or lcp in RAW_TEXT_LCPS:
        return bytes(b)
    i = start
    while i < len(b):
        n = len(b)
        op = b[i]
        after = i + 1                                   # offset of the byte after the opcode
        if after >= len(b) and op > 0xC5:
            break
        if op <= 0xC5:
            if op == 0x46:
                break
            i += 1
        elif op < 0xD0:                                 # integer literal family: payload 4 bytes
            if op & 1 == 0:
                if after & 1:                           # payload would start on an odd address: insert a filler (copy), odd code
                    b.insert(after, b[after])
                    b[i] = op ^ 1
                    i += 6
                else:
                    i += 5
            else:
                if after & 1 == 0:                      # filler form at even address: drop the filler
                    del b[after]
                    b[i] = op ^ 1
                    i += 5
                else:
                    i += 6
        elif op < 0xD7:                                 # two-byte function tokens d0..d6
            i += 2
        elif op == 0xDE:                                # string literal: length byte + text
            i += b[after] + 2 if after < n else 1
        elif op == 0xDF:                                # float, no-filler form
            if after & 1 == 0:
                i += 9
            else:
                b.insert(after, b[after])
                b[i] = 0xDD
                i += 10
        elif op == 0xDD:                                # float, filler form
            if after & 1 == 0:
                del b[after]
                b[i] = 0xDF
                i += 9
            else:
                i += 10
        elif op < 0xE0:                                 # d7..dc, da..: 8-byte payload pairs
            if op & 1 == 0:
                if after & 1:
                    b.insert(after, b[after])
                    b[i] = op - 1
                    i += 10
                else:
                    i += 9
            else:
                if after & 1 == 0:
                    del b[after]
                    b[i] = op + 1
                    i += 9
                else:
                    i += 10
        elif op < 0xF0:                                 # identifier reference, byte index
            i += 2
        else:                                           # identifier reference, word index
            i += 3
    return bytes(b)
