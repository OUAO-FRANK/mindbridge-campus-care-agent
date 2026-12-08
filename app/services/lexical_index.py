from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter, OrderedDict, defaultdict
from dataclasses import dataclass
from threading import Lock

from sqlalchemy.engine import Engine


TOKEN_PATTERN = re.compile(r"[a-z0-9_]+|[\u4e00-\u9fff]+")
KEYWORD_SEPARATOR = re.compile(r"[\s，。！？、；：,.!?;:]+")


@dataclass(frozen=True)
class Chunk:
    id: int
    source: str
    source_index: int
    content: str


def prepare_text(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold()


def tokenize(text: str) -> Counter:
    tokens = Counter()
    for word in TOKEN_PATTERN.findall(text):
        if "\u4e00" <= word[0] <= "\u9fff":
            tokens.update(word)
            tokens.update(word[index:index + 2] for index in range(len(word) - 1))
        else:
            tokens[word] += 1
    return tokens


class LexicalIndex:
    def __init__(self, chunks: tuple[Chunk, ...]):
        self.chunks = {chunk.id: chunk for chunk in chunks}
        self.neighbors = {(chunk.source, chunk.source_index): chunk for chunk in chunks}
        self.terms = {}
        self.text = {}
        self.norms = {}
        postings = defaultdict(dict)
        lengths = {}
        for chunk in chunks:
            text = prepare_text(chunk.content)
            terms = tokenize(text)
            self.text[chunk.id] = text
            self.terms[chunk.id] = terms
            self.norms[chunk.id] = math.sqrt(sum(count * count for count in terms.values()))
            lengths[chunk.id] = terms.total()
            for term, count in terms.items():
                postings[term][chunk.id] = count
        average = sum(lengths.values()) / max(1, len(chunks)) or 1.0
        normalization = {key: 1.5 * (0.25 + 0.75 * length / average) for key, length in lengths.items()}
        self.postings = {}
        for term, matches in postings.items():
            idf = math.log1p((len(chunks) - len(matches) + 0.5) / (len(matches) + 0.5))
            # A contiguous Chinese bigram carries more topic information than a single character.
            weight = 2.5 if len(term) == 2 and "\u4e00" <= term[0] <= "\u9fff" else 1.0
            self.postings[term] = {
                key: weight * idf * (count * 2.5) / (count + normalization[key])
                for key, count in matches.items()
            }

    def scores(self, query_terms: Counter) -> dict[int, float]:
        scores = defaultdict(float)
        for term, count in query_terms.items():
            boost = 1.0 + math.log(count)
            for key, score in self.postings.get(term, {}).items():
                scores[key] += boost * score
        return scores

    def expanded_content(self, chunk: Chunk) -> str:
        return "\n\n".join(
            self.neighbors[key].content
            for key in ((chunk.source, index) for index in range(chunk.source_index - 1, chunk.source_index + 2))
            if key in self.neighbors
        )


class LexicalIndexCache:
    def __init__(self):
        self._indexes: OrderedDict[tuple[Engine, str], LexicalIndex] = OrderedDict()
        self._lock = Lock()

    def get(self, key: tuple[Engine, str]) -> LexicalIndex | None:
        with self._lock:
            index = self._indexes.get(key)
            if index is not None:
                self._indexes.move_to_end(key)
            return index

    def store(self, key: tuple[Engine, str], chunks: tuple[Chunk, ...]) -> LexicalIndex:
        with self._lock:
            if key not in self._indexes:
                self._indexes[key] = LexicalIndex(chunks)
            self._indexes.move_to_end(key)
            if len(self._indexes) > 2:
                self._indexes.popitem(last=False)
            return self._indexes[key]
