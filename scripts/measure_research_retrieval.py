"""Opt-in synthetic ranking comparison; not a web or semantic acceptance test.

No persistent index, network, embeddings, model, user data or new dependency.
Run from the installed project: python scripts/measure_research_retrieval.py
"""
import json
import sqlite3
from contextlib import closing

from jarvis.retrieval import literal_score, terms, words

# Invented documents and dates; expected candidate IDs are fixed in advance.
DOCUMENTS = (
    ("a", 2026, "İstanbul hava ulaşım", "Hava ulaşım ulaşım hava ulaşım"),
    ("b", 2026, "İstanbul metro ulaşım", "Metro bakım duyurusu ulaşım"),
    ("c", 2025, "İstanbul metro ulaşım", "Metro bakım duyurusu ulaşım"),
    ("d", 2026, "Ankara metro", "Metro istasyon bakım"),
    ("e", 2026, "Güneş enerjisi", "Fotovoltaik panel üretimi"),
    ("f", 2026, "Elektrik tüketimi", "Elektrik tüketimi konut"),
    ("g", 2026, "Kent suyu", "Baraj doluluk oranı yağış"),
    ("h", 2026, "Yağış raporu", "Yağış yağış yağış yağış oranı"),
    ("i", 2026, "Çocuk aşı programı", "Sağlık merkezi randevu"),
    ("j", 2026, "Aşı takvimi", "Çocuk sağlık aşı"),
    ("k", 2026, "Kütüphane kitap ödünç", "Kütüphane kitap iade"),
    ("l", 2026, "Kütüphane etkinlik", "Kitap söyleşisi programı"),
)
CASES = (
    ("İstanbul metro bakım", 2026, {"b"}),
    ("İstanbul metro bakım", 2025, {"c"}),
    ("Ankara istasyon bakım", None, {"d"}),
    ("fotovoltaik panel", None, {"e"}),
    ("baraj doluluk yağış", None, {"g"}),
    ("çocuk aşı", None, {"i", "j"}),
    ("kütüphane kitap ödünç", None, {"k"}),
    ("İstanbul ulaşım", None, {"a", "b", "c"}),
    ("güneşten elektrik elde etmek", None, {"e"}),
    ("barajların doluluğu", None, {"g"}),
    ("kütüphaneden kitap almak", None, {"k"}),
    ("volkan patlaması", None, set()),
)


def compare():
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("CREATE VIRTUAL TABLE candidates USING fts5(id UNINDEXED, year UNINDEXED, text, tokenize='unicode61 remove_diacritics 0')")
        db.executemany("INSERT INTO candidates VALUES (?, ?, ?)", (
            (key, year, " ".join(words(title + " " + body)))
            for key, year, title, body in DOCUMENTS))
        results = []
        for query, year, expected in CASES:
            tokens = terms(query)
            scores = [(literal_score(tokens, title, body), key)
                      for key, y, title, body in DOCUMENTS if year is None or year == y]
            baseline = [key for score, key in sorted(scores, key=lambda pair: (-pair[0], pair[1])) if score > 0]
            expression = " OR ".join('"' + token + '"' for token in sorted(tokens))
            bm25 = [key for (key,) in db.execute(
                "SELECT id FROM candidates WHERE candidates MATCH ? AND (? IS NULL OR year = ?) ORDER BY bm25(candidates), id",
                (expression, year, year))] if expression else []
            def measures(ids):
                return {"top1": bool(ids and ids[0] in expected) if expected else not ids,
                        "top3": bool(expected.intersection(ids[:3])) if expected else not ids}
            results.append({"query": query, "year": year, "expected": sorted(expected),
                            "literal": baseline[:3], "bm25": bm25[:3],
                            "literal_scores": measures(baseline), "bm25_scores": measures(bm25)})
        return {"sqlite": sqlite3.sqlite_version, "documents": len(DOCUMENTS),
                "cases": results, "totals": {
                    method: {metric: sum(row[method + "_scores"][metric] for row in results)
                             for metric in ("top1", "top3")}
                    for method in ("literal", "bm25")}}


if __name__ == "__main__":
    print(json.dumps(compare(), ensure_ascii=False, indent=2))
