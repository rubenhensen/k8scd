"""Minimal QR code generator (byte mode, single error-correction block).

Level M for versions 1-3 (up to 42 bytes), level L for versions 4-5 (up to 106
bytes): enough for a URL such as https://stem.example.nl/k/abcd2345.
Only uses the Python standard library. Based on the algorithm from the
QR code specification (ISO/IEC 18004), structured like Project Nayuki's
reference implementation.
"""

# (version, level format bits, data codewords, error correction codewords): all single block
_CAPACITY = [(1, 0, 16, 10), (2, 0, 28, 16), (3, 0, 44, 26), (4, 1, 80, 20), (5, 1, 108, 26)]
_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30]}


def _gf_mul(x, y):
    z = 0
    for i in reversed(range(8)):
        z = (z << 1) ^ ((z >> 7) * 0x11D)
        z ^= ((y >> i) & 1) * x
    return z


def _rs_divisor(degree):
    result = [0] * (degree - 1) + [1]
    root = 1
    for _ in range(degree):
        for j in range(degree):
            result[j] = _gf_mul(result[j], root)
            if j + 1 < degree:
                result[j] ^= result[j + 1]
        root = _gf_mul(root, 0x02)
    return result


def _rs_remainder(data, divisor):
    result = [0] * len(divisor)
    for b in data:
        factor = b ^ result.pop(0)
        result.append(0)
        for i, coef in enumerate(divisor):
            result[i] ^= _gf_mul(coef, factor)
    return result


def _mask_fn(mask, x, y):
    return [
        (x + y) % 2 == 0,
        y % 2 == 0,
        x % 3 == 0,
        (x + y) % 3 == 0,
        (x // 3 + y // 2) % 2 == 0,
        x * y % 2 + x * y % 3 == 0,
        (x * y % 2 + x * y % 3) % 2 == 0,
        ((x + y) % 2 + x * y % 3) % 2 == 0,
    ][mask]


def encode(text):
    """Return the QR code for text as a list of rows of booleans (True = dark)."""
    data = text.encode("utf-8")
    version, level, n_data, n_ec = next((c for c in _CAPACITY if len(data) + 2 <= c[2]), (None,) * 4)
    if version is None:
        raise ValueError("text too long for this small QR encoder")

    # Data bit stream: byte mode, 8-bit length, payload, terminator, padding.
    bits = []
    def put(val, length):
        bits.extend((val >> i) & 1 for i in reversed(range(length)))
    put(0b0100, 4)
    put(len(data), 8)
    for b in data:
        put(b, 8)
    put(0, min(4, n_data * 8 - len(bits)))
    put(0, (-len(bits)) % 8)
    codewords = [int("".join(map(str, bits[i:i + 8])), 2) for i in range(0, len(bits), 8)]
    pad = 0xEC
    while len(codewords) < n_data:
        codewords.append(pad)
        pad ^= 0xEC ^ 0x11
    codewords += _rs_remainder(codewords, _rs_divisor(n_ec))

    size = version * 4 + 17
    mod = [[False] * size for _ in range(size)]
    func = [[False] * size for _ in range(size)]

    def setf(x, y, dark):
        mod[y][x] = dark
        func[y][x] = True

    for i in range(size):  # timing patterns
        setf(6, i, i % 2 == 0)
        setf(i, 6, i % 2 == 0)
    for cx, cy in ((3, 3), (size - 4, 3), (3, size - 4)):  # finder patterns + separators
        for dy in range(-4, 5):
            for dx in range(-4, 5):
                x, y = cx + dx, cy + dy
                if 0 <= x < size and 0 <= y < size:
                    setf(x, y, max(abs(dx), abs(dy)) not in (2, 4))
    pos = _ALIGN[version]
    for i, ax in enumerate(pos):  # alignment patterns
        for j, ay in enumerate(pos):
            if (i, j) in ((0, 0), (0, len(pos) - 1), (len(pos) - 1, 0)):
                continue
            for dy in range(-2, 3):
                for dx in range(-2, 3):
                    setf(ax + dx, ay + dy, max(abs(dx), abs(dy)) != 1)

    def draw_format(mask):
        d = (level << 3) | mask  # format bits: M = 00, L = 01
        rem = d
        for _ in range(10):
            rem = (rem << 1) ^ ((rem >> 9) * 0x537)
        fb = (d << 10 | rem) ^ 0x5412
        bit = lambda i: (fb >> i) & 1 == 1
        for i in range(6):
            setf(8, i, bit(i))
        setf(8, 7, bit(6))
        setf(8, 8, bit(7))
        setf(7, 8, bit(8))
        for i in range(9, 15):
            setf(14 - i, 8, bit(i))
        for i in range(8):
            setf(size - 1 - i, 8, bit(i))
        for i in range(8, 15):
            setf(8, size - 15 + i, bit(i))
        setf(8, size - 8, True)  # dark module

    draw_format(0)  # reserve the format areas

    i = 0  # place data in the zigzag order
    for right in range(size - 1, 0, -2):
        if right <= 6:
            right -= 1
        for vert in range(size):
            for j in range(2):
                x = right - j
                upward = (right + 1) & 2 == 0
                y = size - 1 - vert if upward else vert
                if not func[y][x] and i < len(codewords) * 8:
                    mod[y][x] = (codewords[i >> 3] >> (7 - (i & 7))) & 1 == 1
                    i += 1

    def apply_mask(mask):
        for y in range(size):
            for x in range(size):
                if not func[y][x] and _mask_fn(mask, x, y):
                    mod[y][x] = not mod[y][x]

    def penalty():
        score = 0
        for grid in (mod, [list(c) for c in zip(*mod)]):  # long runs in rows and columns
            for line in grid:
                run, prev = 0, None
                for v in line + [None]:
                    if v == prev:
                        run += 1
                    else:
                        if run >= 5:
                            score += run - 2
                        run, prev = 1, v
                s = "".join("1" if v else "0" for v in line)
                score += 40 * (s.count("10111010000") + s.count("00001011101"))
        for y in range(size - 1):  # 2x2 blocks
            for x in range(size - 1):
                if mod[y][x] == mod[y][x + 1] == mod[y + 1][x] == mod[y + 1][x + 1]:
                    score += 3
        dark = sum(map(sum, mod))
        score += abs(dark * 20 - size * size * 10) // (size * size) * 10
        return score

    best = None
    for m in range(8):
        apply_mask(m)
        draw_format(m)
        p = penalty()
        if best is None or p < best[0]:
            best = (p, m)
        apply_mask(m)  # undo (XOR)
    apply_mask(best[1])
    draw_format(best[1])
    return mod


def svg(text, border=4):
    """Return the QR code for text as an SVG string."""
    m = encode(text)
    n = len(m) + 2 * border
    path = "".join(
        f"M{x + border},{y + border}h1v1h-1z"
        for y, row in enumerate(m) for x, v in enumerate(row) if v
    )
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {n} {n}" shape-rendering="crispEdges">'
            f'<rect width="100%" height="100%" fill="#fff"/><path d="{path}" fill="#000"/></svg>')
