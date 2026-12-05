"""BM25 over effective PostgreSQL simple lexemes, without database state."""

import math

K1 = 1.2
B = 0.75


def effective_frequencies(stream, positions):
    """Use full token-stream counts, admitting only the stored vector's lexemes.

    PostgreSQL caps stored positions at 255 per lexeme and position 16383;
    their count is therefore not a term frequency for long documents.
    """
    if positions.keys() - stream.keys():
        raise ValueError("PG text-search stream does not match the stored lexemes")
    counts = {term: stream[term] for term in positions}
    if any(counts[term] < len(stored) for term, stored in positions.items()):
        raise ValueError("PG text-search stream does not match the stored frequency")
    return counts


def score_bm25(documents, query_terms):
    """Okapi k1=1.2/b=.75 with Lucene IDF over the complete authorized pool.

    Documents map chunk IDs to effective lexeme counts. Nonmatching and empty
    chunks still contribute to N and average length. Repeated query terms
    contribute once; document repetitions retain their real frequency.
    """
    lengths = {chunk_id: sum(counts.values()) for chunk_id, counts in documents.items()}
    total, n = sum(lengths.values()), len(lengths)
    average = total / n if n else 0.0
    frequency = {
        term: sum(term in counts for counts in documents.values())
        for term in dict.fromkeys(query_terms)
    }
    stats = {"document_count": n, "total_length": total, "average_length": average,
             "document_frequency": frequency, "k1": K1, "b": B, "idf": "lucene"}
    idf = {term: math.log1p((n - df + 0.5) / (df + 0.5)) for term, df in frequency.items() if df}
    scores = {}
    if average:
        for chunk_id, counts in documents.items():
            scale = K1 * (1 - B + B * lengths[chunk_id] / average)
            score = math.fsum(
                weight * counts[term] * (K1 + 1) / (counts[term] + scale)
                for term, weight in idf.items() if term in counts
            )
            if score > 0:
                scores[chunk_id] = score
    return scores, stats
