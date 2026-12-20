"""Okapi BM25 over an immutable in-process snapshot of passages.

score(q, d) = sum_t IDF(t) * tf(t,d) * (k1 + 1) / (tf(t,d) + k1 * (1 - b + b * |d| / avgdl))
IDF(t) = ln(1 + (N - df(t) + 0.5) / (df(t) + 0.5))      (the non-negative Lucene variant)

Corpus statistics (N, df, avgdl) come from the whole snapshot; scoring can be restricted to
an eligible subset so metadata filters do not change term weights between queries.
"""

from __future__ import annotations

import math
import re
import threading
from collections import Counter
from dataclasses import dataclass

import snowballstemmer

_TOKEN = re.compile(r"[a-z0-9]+(?:[+#]+|(?:\.[a-z0-9]+)+)?")
_STOP = frozenset(
    """a an and are as at be by for from has have i in is it its of on or our that the
    this to was we will with you your they their them who what which can do not into""".split()
)
# Snowball stemmer objects keep the word being stemmed as internal state, so one shared
# instance breaks ("string index out of range") when searches run at the same time.
# Each thread gets its own.
_local = threading.local()


def _stemmer():
    stemmer = getattr(_local, "stemmer", None)
    if stemmer is None:
        stemmer = _local.stemmer = snowballstemmer.stemmer("english")
    return stemmer


def tokenize(text: str) -> list[str]:
    # Only purely alphabetic words are stemmed; identifiers such as node.js, c++, s3 stay exact.
    stem = _stemmer().stemWord
    return [
        stem(token) if token.isalpha() else token
        for token in _TOKEN.findall(text.lower())
        if token not in _STOP
    ]


@dataclass(frozen=True)
class BM25Hit:
    passage_id: str
    score: float


class BM25Index:
    # Names that match the formula at the top of this file are kept short on purpose:
    #   k1     how quickly repeating a word stops adding score (term-frequency saturation)
    #   b      how much longer passages are penalised (length normalisation)
    #   idf    inverse document frequency per term: rarer words count more
    #   avgdl  average passage length in tokens
    def __init__(self, docs: dict[str, str], k1: float = 1.2, b: float = 0.75):
        self.k1, self.b = k1, b
        self.ids = list(docs)
        self.term_freq: dict[str, Counter] = {}   # passage -> how often each term occurs in it
        self.doc_length: dict[str, int] = {}      # passage -> number of tokens
        doc_freq: Counter = Counter()             # term -> how many passages contain it
        for passage_id, text in docs.items():
            tokens = tokenize(text)
            self.term_freq[passage_id] = Counter(tokens)
            self.doc_length[passage_id] = len(tokens)
            doc_freq.update(set(tokens))
        self.doc_count = len(docs)
        self.avgdl = (sum(self.doc_length.values()) / self.doc_count) if self.doc_count else 0.0
        self.idf = {term: math.log(1 + (self.doc_count - passages_with_term + 0.5) / (passages_with_term + 0.5))
                    for term, passages_with_term in doc_freq.items()}
        # Inverted index so scoring only touches documents that contain a query term.
        self.postings: dict[str, list[str]] = {}
        for passage_id, counts in self.term_freq.items():
            for term in counts:
                self.postings.setdefault(term, []).append(passage_id)

    def search(self, query: str, limit: int, eligible: set[str] | None = None) -> list[BM25Hit]:
        # Look up each query word's posting list and add up its BM25 contribution; rarer words
        # (higher IDF) add more. Ineligible passages are skipped, but IDF and avgdl still come from
        # the whole corpus, so a filter never changes the other passages' scores.
        query_terms = tokenize(query)
        scores: dict[str, float] = {}
        for term in query_terms:  # repeated query terms count repeatedly, as in standard BM25
            idf = self.idf.get(term)
            if idf is None:
                continue
            for passage_id in self.postings[term]:
                if eligible is not None and passage_id not in eligible:
                    continue
                freq = self.term_freq[passage_id][term]
                length_norm = self.k1 * (1 - self.b + self.b * self.doc_length[passage_id] / self.avgdl)
                scores[passage_id] = scores.get(passage_id, 0.0) + idf * freq * (self.k1 + 1) / (freq + length_norm)
        ranked = sorted(scores.items(), key=lambda item: (-item[1], item[0]))
        return [BM25Hit(passage_id, score) for passage_id, score in ranked[:limit]]
