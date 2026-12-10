#!/usr/bin/env python3
"""Collect metadata of novel/story-writing research papers.

Sources (public APIs, metadata only):
- arXiv API (export.arxiv.org)
- Semantic Scholar Graph API (api.semanticscholar.org)
- OpenAlex API (api.openalex.org)

Stored fields only: title/authors/year/date/abstract-or-paper link/DOI/
arXiv id/citation count/source/venue. Abstract text is used transiently
for relevance scoring and is NOT stored. No PDFs/full text downloaded.
Dedup by DOI, then arXiv id, then normalized title; data/seen.json tracks
first-seen for incremental is_new marking.
"""
import csv
import json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent
QUERIES = [
    "long-form story generation large language model",
    "long novel generation LLM",
    "long-form fiction generation language model",
    "story generation coherence large language model",
    "narrative planning language model story",
    "story consistency character consistency LLM writing",
    "LLM creative writing evaluation",
    "book generation large language model chapters",
    "narrative generation plot planning neural",
    "creative writing large language models coherence evaluation",
]
PER_QUERY = 20
UA = {"User-Agent": "novel-paper-radar (metadata collector)"}

FIELDS = [
    "id", "title", "authors", "year", "date", "url", "doi", "arxiv_id",
    "citation_count", "sources", "venue", "matched_queries",
    "relevance_score", "is_new", "first_seen",
]

# Terms that signal relevance to long-novel writing / continuity problems.
KEY_TERMS = [
    "novel", "long-form", "long form", "fiction", "story generation",
    "narrative", "coherence", "consistency", "creative writing",
    "plot", "chapter", "book generation", "storytelling",
]


def fetch(url, timeout=30):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def fetch_json(url, retries=1):
    for attempt in range(retries + 1):
        try:
            return json.loads(fetch(url).decode("utf-8", "replace"))
        except urllib.error.HTTPError as e:
            if e.code in (429, 503) and attempt < retries:
                wait = 10 * (attempt + 1)
                print(f"HTTP {e.code}, sleeping {wait}s: {url[:90]}")
                time.sleep(wait)
                continue
            raise
    return {}


def norm_title(t):
    return re.sub(r"[^a-z0-9]+", " ", (t or "").lower()).strip()


def relevance(title, abstract, matched):
    text = f"{title} {abstract}".lower()
    score = 0.0
    for term in KEY_TERMS:
        if term in (title or "").lower():
            score += 3
        elif term in text:
            score += 1
    score += min(len(matched), 5) * 2
    return score


def add_paper(papers, rec, query):
    """Merge rec into papers dict keyed by doi/arxiv/normalized title."""
    doi = (rec.get("doi") or "").lower().strip()
    arxiv = (rec.get("arxiv_id") or "").strip()
    key = f"doi:{doi}" if doi else (f"arxiv:{arxiv}" if arxiv else f"title:{norm_title(rec['title'])}")
    # Also merge cross-source duplicates that share title but differ in key type.
    if key not in papers:
        nt = norm_title(rec["title"])
        for k, v in papers.items():
            if norm_title(v["title"]) == nt and nt:
                key = k
                break
    if key not in papers:
        rec["_queries"] = set()
        rec["_sources"] = set()
        rec["_abstract"] = rec.pop("abstract", "") or ""
        papers[key] = rec
    p = papers[key]
    p["_queries"].add(query)
    p["_sources"].add(rec["source"])
    # Fill/upgrade fields from later sources.
    if rec.get("citation_count") is not None:
        p["citation_count"] = max(p.get("citation_count") or 0, rec["citation_count"])
    for f in ("doi", "arxiv_id", "venue", "date", "url"):
        if not p.get(f) and rec.get(f):
            p[f] = rec[f]
    if not p.get("year") and rec.get("year"):
        p["year"] = rec["year"]
    if len(rec.get("authors") or "") > len(p.get("authors") or ""):
        p["authors"] = rec["authors"]
    if len(rec.get("abstract") or "") > len(p.get("_abstract") or ""):
        p["_abstract"] = rec["abstract"]


def from_arxiv(query, papers, errors):
    terms = [w for w in re.split(r"\s+", query) if len(w) > 2]
    q = urllib.parse.quote(" AND ".join(f'all:"{w}"' for w in terms))
    url = (
        "https://export.arxiv.org/api/query"
        f"?search_query={q}&start=0&max_results={PER_QUERY}"
        "&sortBy=relevance&sortOrder=descending"
    )
    try:
        root = ET.fromstring(fetch(url))
    except Exception as e:
        errors[f"arxiv|{query}"] = f"{type(e).__name__}: {e}"
        return 0
    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    n = 0
    for entry in root.findall("a:entry", ns):
        title = " ".join((entry.findtext("a:title", "", ns) or "").split())
        if not title:
            continue
        abs_url = entry.findtext("a:id", "", ns) or ""
        arxiv_id = abs_url.rsplit("/abs/", 1)[-1] if "/abs/" in abs_url else ""
        arxiv_id = re.sub(r"v\d+$", "", arxiv_id)
        published = entry.findtext("a:published", "", ns) or ""
        doi_el = entry.find("arxiv:doi", ns)
        authors = "; ".join(
            (a.findtext("a:name", "", ns) or "")
            for a in entry.findall("a:author", ns)
        )
        add_paper(papers, {
            "title": title, "authors": authors,
            "year": int(published[:4]) if published[:4].isdigit() else None,
            "date": published[:10], "url": abs_url,
            "doi": (doi_el.text if doi_el is not None else "") or "",
            "arxiv_id": arxiv_id, "citation_count": None,
            "source": "arxiv", "venue": "arXiv",
            "abstract": entry.findtext("a:summary", "", ns) or "",
        }, query)
        n += 1
    return n


def from_semantic_scholar(query, papers, errors):
    params = urllib.parse.urlencode({
        "query": query, "limit": PER_QUERY,
        "fields": "title,authors,year,publicationDate,citationCount,externalIds,url,venue,abstract",
    })
    url = f"https://api.semanticscholar.org/graph/v1/paper/search?{params}"
    try:
        data = fetch_json(url, retries=0)
    except Exception as e:
        errors[f"semanticscholar|{query}"] = f"{type(e).__name__}: {e}"
        return 0
    n = 0
    for it in data.get("data") or []:
        if not it.get("title"):
            continue
        ext = it.get("externalIds") or {}
        add_paper(papers, {
            "title": " ".join(it["title"].split()),
            "authors": "; ".join(a.get("name", "") for a in it.get("authors") or []),
            "year": it.get("year"), "date": it.get("publicationDate") or "",
            "url": it.get("url") or "",
            "doi": ext.get("DOI") or "", "arxiv_id": ext.get("ArXiv") or "",
            "citation_count": it.get("citationCount"),
            "source": "semanticscholar", "venue": it.get("venue") or "",
            "abstract": it.get("abstract") or "",
        }, query)
        n += 1
    return n


def from_openalex(query, papers, errors):
    params = urllib.parse.urlencode({
        "search": query, "per-page": PER_QUERY,
        "select": "id,title,authorships,publication_year,publication_date,cited_by_count,doi,ids,primary_location",
    })
    url = f"https://api.openalex.org/works?{params}"
    try:
        data = fetch_json(url, retries=0)  # OpenAlex may 429 on shared IPs; record, do not stall
    except Exception as e:
        errors[f"openalex|{query}"] = f"{type(e).__name__}: {e}"
        return 0
    n = 0
    for it in data.get("results") or []:
        if not it.get("title"):
            continue
        doi = (it.get("doi") or "").replace("https://doi.org/", "")
        loc = (it.get("primary_location") or {})
        venue = ((loc.get("source") or {}).get("display_name") or "")
        landing = loc.get("landing_page_url") or (f"https://doi.org/{doi}" if doi else it.get("id") or "")
        add_paper(papers, {
            "title": " ".join(it["title"].split()),
            "authors": "; ".join(
                (a.get("author") or {}).get("display_name", "")
                for a in it.get("authorships") or []
            ),
            "year": it.get("publication_year"),
            "date": it.get("publication_date") or "",
            "url": landing, "doi": doi, "arxiv_id": "",
            "citation_count": it.get("cited_by_count"),
            "source": "openalex", "venue": venue, "abstract": "",
        }, query)
        n += 1
    return n


def main():
    tz = timezone(timedelta(hours=8))
    today = datetime.now(tz).strftime("%Y-%m-%d")
    seen_path = ROOT / "data" / "seen.json"
    seen = {}
    if seen_path.exists():
        seen = json.loads(seen_path.read_text(encoding="utf-8"))

    papers, errors, counts = {}, {}, {"arxiv": 0, "semanticscholar": 0, "openalex": 0}
    for query in QUERIES:
        counts["arxiv"] += from_arxiv(query, papers, errors)
        print(f"arxiv {query!r}: dedup total {len(papers)}", flush=True)
        time.sleep(3)  # arXiv API etiquette: ~1 req / 3s
        counts["semanticscholar"] += from_semantic_scholar(query, papers, errors)
        print(f"s2 {query!r}: dedup total {len(papers)}", flush=True)
        time.sleep(3)
        counts["openalex"] += from_openalex(query, papers, errors)
        print(f"openalex {query!r}: dedup total {len(papers)}", flush=True)
        time.sleep(0.5)

    rows, new_count = [], 0
    for key, p in papers.items():
        is_new = key not in seen
        if is_new:
            seen[key] = today
            new_count += 1
        score = relevance(p["title"], p.pop("_abstract", ""), p["_queries"])
        score += math.log1p(p.get("citation_count") or 0)
        rows.append({
            "id": key,
            "title": p["title"],
            "authors": p.get("authors", ""),
            "year": p.get("year") or "",
            "date": p.get("date", ""),
            "url": p.get("url", ""),
            "doi": p.get("doi", ""),
            "arxiv_id": p.get("arxiv_id", ""),
            "citation_count": p.get("citation_count") if p.get("citation_count") is not None else "",
            "sources": ";".join(sorted(p["_sources"])),
            "venue": p.get("venue", ""),
            "matched_queries": ";".join(sorted(p["_queries"])),
            "relevance_score": round(score, 2),
            "is_new": is_new,
            "first_seen": seen[key],
        })
    rows.sort(key=lambda x: (-x["relevance_score"], x["title"].lower()))

    out_dir = ROOT / "data" / today
    out_dir.mkdir(parents=True, exist_ok=True)
    for path in (out_dir / "papers.csv", ROOT / "data" / "latest.csv"):
        with open(path, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=FIELDS)
            w.writeheader()
            w.writerows(rows)
    with open(out_dir / "papers.jsonl", "w", encoding="utf-8") as f:
        for r in rows:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    seen_path.write_text(
        json.dumps(seen, ensure_ascii=False, indent=0, sort_keys=True),
        encoding="utf-8",
    )
    summary = {
        "date": today,
        "total_dedup": len(rows),
        "new_papers": new_count,
        "known_total": len(seen),
        "queries": QUERIES,
        "per_query": PER_QUERY,
        "raw_counts_by_source": counts,
        "errors": errors,
        "top10_by_relevance": [
            {"title": r["title"], "year": r["year"],
             "citation_count": r["citation_count"], "url": r["url"],
             "relevance_score": r["relevance_score"]}
            for r in rows[:10]
        ],
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
