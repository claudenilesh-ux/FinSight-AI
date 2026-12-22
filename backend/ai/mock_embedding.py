# A pretend embedding model for tests and CI (spec 05, "Mock embedding").
#
# It turns a text into 768 numbers without any network or model download:
#   1. take the words (runs of a-z and 0-9) of the lower-cased text, minus stop words
#   2. each word gives the feature "w:<word>" (weight 1.0), and each three-letter
#      piece of "#<word>#" gives "c:<piece>" (weight 0.5), so "covenant" and
#      "covenants" share most pieces
#   3. each feature is hashed with blake2b to an index (0 to 767) and a sign (+1 or -1);
#      the weight times the sign is added at that index
#   4. the vector is divided by its length, so its length is 1
#
# blake2b gives the same hash in every process. Python's own hash() does not.
# It only matches words: it knows nothing about meaning (see the spec).

import hashlib
import math
import re

DIMENSIONS = 768

STOP_WORDS = frozenset(
    [
        "a", "an", "and", "are", "as", "at", "be", "by", "did", "do", "does", "for",
        "from", "has", "have", "how", "in", "is", "it", "its", "of", "on", "or", "the",
        "this", "that", "to", "was", "were", "what", "when", "where", "which", "who",
        "whom", "will", "with",
    ]
)  # fmt: skip

WORD_WEIGHT = 1.0
PIECE_WEIGHT = 0.5

WORD_PATTERN = re.compile(r"[a-z0-9]+")


# The words of a text that are not stop words, in order.
def words_of(text: str) -> list[str]:
    words = []
    for word in WORD_PATTERN.findall(text.lower()):
        if word not in STOP_WORDS:
            words.append(word)
    return words


# The three-letter pieces of "#<word>#", for example "#co", "cov", ..., "nt#".
def pieces_of(word: str) -> list[str]:
    marked = "#" + word + "#"
    pieces = []
    for start in range(len(marked) - 2):
        pieces.append(marked[start : start + 3])
    return pieces


# Every feature of a text with its weight, such as ("w:covenant", 1.0).
def features_of(text: str) -> list[tuple[str, float]]:
    features = []
    for word in words_of(text):
        features.append(("w:" + word, WORD_WEIGHT))
        for piece in pieces_of(word):
            features.append(("c:" + piece, PIECE_WEIGHT))
    return features


# Where a feature goes in the vector, and with which sign.
# Index: the first 4 bytes of the hash as a big-endian number, modulo 768.
# Sign: +1 if the 5th byte is odd, else -1.
def feature_slot(feature: str) -> tuple[int, int]:
    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
    index = int.from_bytes(digest[0:4], "big") % DIMENSIONS
    if digest[4] % 2 == 1:
        sign = 1
    else:
        sign = -1
    return index, sign


# The vector [1, 0, 0, ...], used for a text with no features.
def fixed_vector() -> list[float]:
    vector = [0.0] * DIMENSIONS
    vector[0] = 1.0
    return vector


def mock_vector(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for feature, weight in features_of(text):
        index, sign = feature_slot(feature)
        vector[index] = vector[index] + weight * sign

    total = 0.0
    for number in vector:
        total = total + number * number
    length = math.sqrt(total)

    # No features, or features that cancelled out: there is nothing to divide.
    if length == 0:
        return fixed_vector()

    normalised = []
    for number in vector:
        normalised.append(number / length)
    return normalised
