"""Decimal text -> GFA packed float, a port of the 3.78 editor's own number scanner.

The editor (gbe.prg, text offsets 0x470fe-0x47600) builds a 48-bit mantissa digit by digit,
multiplies by 10 with its own 48-bit rounding for each positive decimal exponent step, and for
negative steps divides by a power of ten it built the same way, using 16-bit long division
steps (divu.w) and a fixed-threshold rounding of the remainder.  It is NOT a correctly rounded
conversion, so about a quarter of the decimal literals differ in the last mantissa bits from
what a double would give.  This module reproduces it with plain integers; tools/_float_port_test.py
checks it against the editor's own routine run under emulation.

Returns (d0, d1, d2): 32-bit mantissa high part (explicit leading 1 in bit 31), 16-bit low part
and the biased exponent word (0x3ff = 2**0), the same registers the editor stores in the file.
"""

M32 = 0xFFFFFFFF


def _norm(d0, d1, d2):
    """0x47088: shift left until bit 31 of d0 is set, decrementing the exponent."""
    if d0 == 0 and d1 == 0:
        return d0, d1, d2
    if d0 == 0:
        # 0x4708e: whole mantissa in the low word
        d0 = (d1 << 16) & M32
        d1 = 0
        d2 -= 0x20
        # falls into the generic shift below
    k = 0
    while not (d0 & 0x80000000):
        d0 = ((d0 << 1) | (d1 >> 15)) & M32
        d1 = (d1 << 1) & 0xFFFF
        k += 1
    return d0, d1, d2 - k


def _mul10(d0, d1, d2):
    """0x470b4: x*10 as (x + x/4) * 8 with the bit shifted out as rounding."""
    if d2 == 0:
        return d0, d1, d2
    d2 += 3
    d3 = d0 >> 2
    d4 = ((d0 & 3) << 14) | (d1 >> 2)
    x = (d1 >> 1) & 1
    t = d1 + d4 + x
    d1 = t & 0xFFFF
    c = t >> 16
    t = d0 + d3 + c
    d0 = t & M32
    if t >> 32:
        d1 = ((d0 & 1) << 15) | (d1 >> 1)
        d0 = (d0 >> 1) | 0x80000000
        d2 += 1
    return d0, d1, d2


def _divu(d0, dw):
    """68000 divu.w: returns the new d0 (remainder<<16 | quotient) or None on overflow."""
    q, r = divmod(d0, dw)
    if q > 0xFFFF:
        return None
    return (r << 16) | q


def _epilogue(rem, q0, q1, q2, d2):
    """0x474f4 / 0x475ae: assemble the quotient words, normalise with remainder bits, round."""
    d3 = rem
    d1 = q2
    d0 = ((q0 << 16) | q1) & M32
    if not (d0 & 0x80000000):
        while True:
            c = d3 >> 31
            d3 = (d3 << 1) & M32
            t = (d1 << 1) | c
            d1 = t & 0xFFFF
            t = (d0 << 1) | (t >> 16)
            d0 = t & M32
            if d0 & 0x80000000:
                break                       # dbmi falls through, no decrement
            d2 = (d2 - 1) & 0xFFFF
            if d2 == 0xFFFF:
                break
        d2 = (d2 - 1) & 0xFFFF
        if d2 & 0x8000:
            return 0, 0, 0
    carry = d3 >> 31
    d3 = (d3 << 1) & M32
    if carry or (d3 & 0x80000000):
        d1 += 1
        if d1 > 0xFFFF:
            d1 = 0
            d0 += 1
            if d0 > M32:
                d0 = 0x80000000
                d1 = 0x8000 if False else 0
                d2 += 1
    return d0, d1, d2 & 0xFFFF


def _div(d0, d1, d2, d3, d4, d5):
    """0x4742c: (d0:d1, exp d2) / (d3:d4, exp d5); d3 is the 32-bit high part of the divisor."""
    d2 = d2 - d5 + 0x3FF
    if d2 < 0:
        return 0, 0, 0
    # halve the dividend
    d1 = ((d0 & 1) << 15) | (d1 >> 1)
    d0 >>= 1
    v1 = d3 >> 16
    v2 = d3 & 0xFFFF
    stack = []

    def ovf_path(d0, d1, q_after):
        raise _Overflow()

    if d4 == 0:
        r = _divu(d0, v1)
        if r is None:
            raise _Overflow()
        if v2 != 0:
            q = r & 0xFFFF
            d0 = (r & 0xFFFF0000) | d1
            d6 = q * v2
            tot = d0 - d6
            if tot < 0:
                tot &= M32
                while True:
                    q -= 1
                    tot += d3
                    carry = tot >> 32
                    tot &= M32
                    if carry:
                        break
            d0 = tot
            qs = [q]
            d1 = 0
            for step in (1, 2):
                r = _divu(d0, v1)
                if r is None:
                    raise _Overflow()
                q = r & 0xFFFF
                d0 = (r & 0xFFFF0000) | d1
                d6 = q * v2
                tot = d0 - d6
                if tot < 0:
                    tot &= M32
                    while True:
                        q -= 1
                        tot += d3
                        carry = tot >> 32
                        tot &= M32
                        if carry:
                            break
                d0 = tot
                qs.append(q)
            return _epilogue(d0, qs[0], qs[1], qs[2], d2)
        # divisor = v1:0:0
        q0 = r & 0xFFFF
        d0 = (r & 0xFFFF0000) | d1
        r = _divu(d0, v1)
        if r is None:
            raise _Overflow()
        q1 = r & 0xFFFF
        d0 = r & 0xFFFF0000
        r = _divu(d0, v1)
        if r is None:
            raise _Overflow()
        q2 = r & 0xFFFF
        return _epilogue(r, q0, q1, q2, d2)
    # divisor with a non-zero low word
    qs = []
    cur = d0
    low = d1
    for step in range(3):
        r = _divu(cur, v1)
        if r is None:
            raise _Overflow()
        q = r & 0xFFFF
        cur = (r & 0xFFFF0000) | low
        d6 = q * v2
        d7 = q * d4
        t = (d6 & 0xFFFF) + (d7 >> 16)
        d6 = (d6 & 0xFFFF0000) | (t & 0xFFFF)
        if t > 0xFFFF:
            d6 = (d6 + 0x10000) & M32
        lo = d7 & 0xFFFF
        low = (-lo) & 0xFFFF
        borrow = 1 if lo else 0
        tot = cur - d6 - borrow
        if tot < 0:
            while True:
                q -= 1
                t = low + d4
                low = t & 0xFFFF
                tot = (tot & M32) + d3 + (t >> 16)
                if tot >> 32:
                    tot &= M32
                    break
        cur = tot & M32
        qs.append(q & 0xFFFF)
    return _epilogue(cur, qs[0], qs[1], qs[2], d2)


class _Overflow(Exception):
    pass


def decimal_to_float(text: str):
    """Port of 0x470fe for a plain unsigned decimal literal ('76.2', '1e10', '.5'). None if unsupported."""
    s = text.strip()
    i = 0
    n = len(s)
    d0 = d1 = 0
    d6 = 0
    first = True
    if i < n and s[i] == ".":
        i += 1
        frac = True
    else:
        if i >= n or not s[i].isdigit():
            return None
        d1 = int(s[i])
        i += 1
        frac = False
        while i < n and s[i].isdigit():
            if d0 < 0x0FFFFFFF:
                m = ((d0 << 16) | d1) * 10 + int(s[i])
                d0, d1 = (m >> 16) & M32, m & 0xFFFF
            else:
                d6 += 1
            i += 1
        if i < n and s[i] == ".":
            i += 1
            frac = True
    if frac:
        while i < n and s[i].isdigit():
            if d0 < 0x0FFFFFFF:
                m = ((d0 << 16) | d1) * 10 + int(s[i])
                d0, d1 = (m >> 16) & M32, m & 0xFFFF
                d6 -= 1
            i += 1
    if i < n and s[i] in "eE":
        i += 1
        neg = False
        if i < n and s[i] in "+-":
            neg = s[i] == "-"
            i += 1
        v = 0
        while i < n and s[i].isdigit():
            v = v * 10 + int(s[i])
            i += 1
        d6 += -v if neg else v
    if i != n:
        return None
    d2 = 0x42E
    if d0 == 0 and d1 == 0:
        return 0, 0, 0
    d0, d1, d2 = _norm(d0, d1, d2)
    if d6 >= 0:
        for _ in range(d6):
            d0, d1, d2 = _mul10(d0, d1, d2)
        d0, d1, d2 = _norm(d0, d1, d2)
        return d0, d1, d2 & 0xFFFF
    p0, p1, p2 = 0x80000000, 0, 0x3FF
    for _ in range(-d6):
        p0, p1, p2 = _mul10(p0, p1, p2)
    try:
        return _div(d0, d1, d2, p0, p1, p2)
    except _Overflow:
        return None
