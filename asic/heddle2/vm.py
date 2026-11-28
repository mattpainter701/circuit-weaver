"""Reference machine for the Heddle 2 base. This file is the specification.

A model is an image: a short program of vector instructions plus the weights
they read. The machine executes the program once per token using integers
only. Growing the model changes the image, not the machine. The RTL engine is
checked against this code write for write.

Three stores:
  P  program store, 32-bit words, eight per instruction.
  W  weight store, words of 2*LANES bits. A word holds LANES ternary weights
     (2 bits each: 0 zero, 1 plus one, 3 minus one). Four consecutive words
     also read as LANES signed bytes, for embedding and sampler tables.
  A  activation memory, words of LANES signed bytes. Every vector is a whole
     number of words. Values are clamped to -127..127.

Only the Python standard library is used.
"""
import struct
from math import isqrt

MAGIC = b"HDL2"
VERSION = 1
HEADER = struct.Struct("<4sHHIIIIHHI")  # magic, version, lanes, p_words, w_words, a_words, seed, vocab, context, flags
(END, EMBED, ADD, MATVEC, DOT, MIX, EXPW, SUM, RECIP, RSQRT, SCALE, COPY, OUT) = range(13)
NAMES = ["END", "EMBED", "ADD", "MATVEC", "DOT", "MIX", "EXPW", "SUM", "RECIP", "RSQRT", "SCALE", "COPY", "OUT"]
LFSR_MASK = (1 << 31) - 1
NOISE_STEP = 0x9E3779B97F4A7C15  # per-word multiplier of the test pattern for uninitialized memory
# Attention weights fall by half every 8 score steps: round(127 * 2 ** (-k / 8)).
POW2 = [127, 116, 107, 98, 90, 82, 76, 69]
RECIP_TABLE = [min(255, 32768 // s) for s in range(128, 256)]             # indexed by s - 128
RSQRT_TABLE = [min(255, isqrt((1 << 22) // s)) for s in range(64, 256)]   # indexed by s - 64


def clamp(value, low=-127, high=127):
    return low if value < low else high if value > high else value


def lfsr_advance(state):
    """Five steps of the Fibonacci LFSR x^31 + x^28 + 1, as in Heddle 1."""
    for _ in range(5):
        state = ((state << 1) | (((state >> 30) ^ (state >> 27)) & 1)) & LFSR_MASK
    return state


def reciprocal(acc, adjust):
    """(mantissa, shift) with x * mantissa >> shift close to x * 128 / acc."""
    if acc <= 0:
        return 0, 0
    bits = acc.bit_length()
    top = acc >> (bits - 8) if bits >= 8 else acc << (8 - bits)
    return RECIP_TABLE[top - 128], clamp(bits + adjust, 0, 31)


def reciprocal_root(acc, adjust):
    """(mantissa, shift) with x * mantissa >> shift proportional to x / sqrt(acc)."""
    if acc <= 0:
        return 0, 0
    bits = acc.bit_length() + (acc.bit_length() & 1)
    top = acc >> (bits - 8) if bits >= 8 else acc << (8 - bits)
    return RSQRT_TABLE[top - 64], clamp((bits >> 1) + adjust, 0, 31)


class Image:
    """A packed model: header, program words and weight words."""

    def __init__(self, lanes, program, weights, a_words, vocab, context, seed=0x2C0FFEE5):
        self.lanes, self.program, self.weights = lanes, list(program), list(weights)
        self.a_words, self.vocab, self.context, self.seed = a_words, vocab, context, seed
        if lanes % 4 or len(self.program) % 8 or not 0 < seed <= LFSR_MASK:
            raise ValueError("malformed image")

    def pack(self):
        width = self.lanes // 4
        body = struct.pack(f"<{len(self.program)}I", *self.program)
        body += b"".join(word.to_bytes(width, "little") for word in self.weights)
        header = HEADER.pack(MAGIC, VERSION, self.lanes, len(self.program), len(self.weights), self.a_words,
                             self.seed, self.vocab, self.context, 0)
        return header + body

    @classmethod
    def unpack(cls, data):
        magic, version, lanes, p_words, w_words, a_words, seed, vocab, context, _ = HEADER.unpack_from(data)
        if magic != MAGIC or version != VERSION:
            raise ValueError("not a Heddle 2 image of a supported version")
        at, width = HEADER.size, lanes // 4
        program = struct.unpack_from(f"<{p_words}I", data, at)
        at += 4 * p_words
        weights = [int.from_bytes(data[at + i * width:at + (i + 1) * width], "little") for i in range(w_words)]
        if len(data) != at + w_words * width:
            raise ValueError("image length does not match its header")
        return cls(lanes, program, weights, a_words, vocab, context, seed)


class Machine:
    """Architectural state and exact semantics of every instruction."""

    def __init__(self, image, trace=None, noise=False):
        self.image, self.lanes = image, image.lanes
        self.act = [0] * (image.a_words * image.lanes)
        if noise:  # power-up contents are arbitrary; this fixed pattern stands in for them
            for word in range(image.a_words):
                value = (word + 1) * NOISE_STEP
                self.act[word * image.lanes:(word + 1) * image.lanes] = [
                    (value >> 8 * k & 0xFF) - ((value >> 8 * k & 0x80) << 1) for k in range(image.lanes)]
        self.trace = trace  # optional list receiving (word address, packed word) for every write
        self.clear()

    def clear(self):
        """Forget the context. Activation memory is not erased; position masks hide stale entries."""
        self.pos, self.out, self.lfsr = 0, 0, self.image.seed
        self.acc = self.scale_m = self.scale_e = 0

    @property
    def full(self):
        return self.pos >= self.image.context

    # ---- store access ----------------------------------------------------
    def _trits(self, word):
        """LANES ternary weights of one weight word."""
        value = self.image.weights[word]
        return [(value >> 2 * k & 1) * (1 - (value >> 2 * k & 2)) for k in range(self.lanes)]

    def _bytes(self, word):
        """LANES signed bytes read from four consecutive weight words."""
        value = 0
        for part in range(4):
            value |= self.image.weights[word + part] << (2 * self.lanes * part)
        return [(value >> 8 * k & 0xFF) - ((value >> 8 * k & 0x80) << 1) for k in range(self.lanes)]

    def _read(self, word):
        return self.act[word * self.lanes:(word + 1) * self.lanes]

    def _write(self, word, values):
        self.act[word * self.lanes:(word + 1) * self.lanes] = values
        if self.trace is not None:
            self.trace.append((word, sum((value & 0xFF) << 8 * k for k, value in enumerate(values))))

    # ---- execution -------------------------------------------------------
    def step(self, token, sample=False):
        """Consume one token, run the program and return the predicted token."""
        if self.full:
            raise RuntimeError("context is full; clear first")
        lanes, program, pc = self.lanes, self.image.program, 0
        while True:
            head, dst, a, b, _, n1, n2, n3 = program[pc:pc + 8]
            pc += 8
            op, flag = head & 0xFF, head >> 8 & 1
            imm = (head >> 16) - ((head >> 16 & 0x8000) << 1)
            if op == END:
                self.pos += 1
                return self.out
            if op == EMBED:  # dst <- row of a byte table, selected by the token or the position
                row = (self.pos if flag else token) * n1
                for i in range(n1):
                    self._write(dst + i, self._bytes(a + 4 * (row + i)))
            elif op == ADD:
                for i in range(n1):
                    self._write(dst + i, [clamp(x + y) for x, y in zip(self._read(a + i), self._read(b + i))])
            elif op == MATVEC:  # n1 rows of n2 weight words; flag selects ReLU
                results = []
                for row in range(n1):
                    acc = 0
                    for column in range(n2):
                        trits = self._trits(b + row * n2 + column)
                        acc += sum(t * x for t, x in zip(trits, self._read(a + column)))
                    results.append(clamp(acc >> imm, 0 if flag else -127))
                    if len(results) == lanes:
                        self._write(dst + row // lanes, results)
                        results = []
            elif op == DOT:  # one score per stored vector: a . b[t]
                results = []
                for t in range(n2):
                    acc = 0
                    for i in range(n1):
                        acc += sum(x * y for x, y in zip(self._read(a + i), self._read(b + t * n3 + i)))
                    results.append(clamp(acc >> imm))
                    if len(results) == lanes:
                        self._write(dst + t // lanes, results)
                        results = []
            elif op == MIX:  # weighted sum of stored vectors
                weights = [w for i in range(n2 // lanes) for w in self._read(a + i)]
                for i in range(n1):
                    acc = [0] * lanes
                    for t in range(n2):
                        vector = self._read(b + t * n3 + i)
                        acc = [s + weights[t] * v for s, v in zip(acc, vector)]
                    self._write(dst + i, [clamp(s >> imm) for s in acc])
            elif op == EXPW:  # scores -> unnormalized attention weights over positions 0..pos
                scores = [s for i in range(n1 // lanes) for s in self._read(a + i)]
                top = max(scores[:self.pos + 1])
                for i in range(n1 // lanes):
                    word = []
                    for t in range(i * lanes, (i + 1) * lanes):
                        gap = top - scores[t]
                        word.append(POW2[gap & 7] >> (gap >> 3) if t <= self.pos else 0)
                    self._write(dst + i, word)
            elif op == SUM:  # flag selects the sum of squares
                self.acc = sum(x * x if flag else x for i in range(n1) for x in self._read(a + i))
            elif op == RECIP:
                self.scale_m, self.scale_e = reciprocal(self.acc, imm)
            elif op == RSQRT:
                self.scale_m, self.scale_e = reciprocal_root(self.acc, imm)
            elif op == SCALE:
                for i in range(n1):
                    self._write(dst + i, [clamp(x * self.scale_m >> self.scale_e) for x in self._read(a + i)])
            elif op == COPY:  # flag adds pos * n2 to the destination (per-position storage)
                base = dst + (self.pos * n2 if flag else 0)
                for i in range(n1):
                    self._write(base + i, self._read(a + i))
            elif op == OUT:  # first maximum wins; b points at a 32-byte sampler table, 0 for none
                best = None
                noise = [x for part in range(32 // lanes) for x in self._bytes(b + 4 * part)] if b else None
                for index in range(n1):
                    score = self.act[a * lanes + index]
                    if sample and noise:
                        score += noise[self.lfsr & 31]
                    self.lfsr = lfsr_advance(self.lfsr)
                    if best is None or score > best:
                        best, self.out = score, index
            else:
                raise ValueError(f"unknown opcode {op}")
