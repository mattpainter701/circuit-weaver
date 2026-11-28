"""Byte-pair tokenizer built from the vocabulary stored inside a GGUF file.

Only the vocabulary kind and pre-tokenizer named in SUPPORTED are accepted.
Needs the third-party `regex` package for Unicode character classes.
"""
import regex

# pre-tokenizer name in the file -> the pattern llama.cpp applies for it
SUPPORTED = {
    "qwen2": r"(?:'[sS]|'[tT]|'[rR][eE]|'[vV][eE]|'[mM]|'[lL][lL]|'[dD])|[^\r\n\p{L}\p{N}]?\p{L}+|\p{N}|"
             r" ?[^\s\p{L}\p{N}]+[\r\n]*|\s*[\r\n]+|\s+(?!\S)|\s+",
}
CONTROL, USER_DEFINED = 3, 4


def byte_alphabet():
    """The printable stand-in character for each byte value, as in GPT-2 vocabularies."""
    keep = list(range(33, 127)) + list(range(161, 173)) + list(range(174, 256))
    table, spare = {}, 256
    for value in range(256):
        if value in keep:
            table[value] = chr(value)
        else:
            table[value], spare = chr(spare), spare + 1
    return table


class Tokenizer:
    def __init__(self, metadata):
        kind, pre = metadata.get("tokenizer.ggml.model"), metadata.get("tokenizer.ggml.pre")
        if kind != "gpt2" or pre not in SUPPORTED:
            raise ValueError(f"unsupported tokenizer {kind}/{pre}")
        self.tokens = metadata["tokenizer.ggml.tokens"]
        self.ids = {text: number for number, text in enumerate(self.tokens)}
        self.rank = {tuple(line.split(" ", 1)): number
                     for number, line in enumerate(metadata["tokenizer.ggml.merges"])}
        self.split = regex.compile(SUPPORTED[pre])
        self.alphabet = byte_alphabet()
        self.bytes_of = {char: value for value, char in self.alphabet.items()}
        kinds = metadata["tokenizer.ggml.token_type"]
        special = [text for text, kind in zip(self.tokens, kinds) if kind in (CONTROL, USER_DEFINED)]
        self.special = set(special)
        self.special_split = regex.compile("(" + "|".join(
            regex.escape(text) for text in sorted(special, key=len, reverse=True)) + ")") if special else None

    def _merge(self, word):
        """Apply merges to a list of symbols, lowest rank first."""
        while len(word) > 1:
            best = min(zip(word, word[1:]), key=lambda pair: self.rank.get(pair, float("inf")))
            if best not in self.rank:
                break
            merged, at = [], 0
            while at < len(word):
                if at + 1 < len(word) and (word[at], word[at + 1]) == best:
                    merged.append(word[at] + word[at + 1])
                    at += 2
                else:
                    merged.append(word[at])
                    at += 1
            word = merged
        return word

    def encode(self, text):
        """Token numbers for a string. Special tokens written out in the text are recognized."""
        out = []
        for piece in (self.special_split.split(text) if self.special_split else [text]):
            if piece in self.special:
                out.append(self.ids[piece])
                continue
            for word in self.split.findall(piece):
                symbols = self._merge([self.alphabet[value] for value in word.encode("utf-8")])
                out.extend(self.ids[symbol] for symbol in symbols)
        return out

    def token_bytes(self, number):
        text = self.tokens[number]
        if text in self.special:
            return text.encode("utf-8")
        return bytes(self.bytes_of[char] for char in text)

    def decode(self, numbers):
        return b"".join(self.token_bytes(number) for number in numbers).decode("utf-8", errors="replace")
