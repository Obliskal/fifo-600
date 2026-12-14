#!/usr/bin/env python3
"""
targets/build_sites.py: make targets/sites.txt, the AI websites the bots visit.

Run it again whenever you want a fresh list (about 1 GB of downloads):
    .venv/bin/python targets/build_sites.py --sf-ai-map ../sf-ai-map

Where the sites come from, best first (the list stops at --limit, 47,400):
  1. sf-ai-map      the SF AI startups already mapped in ../sf-ai-map (domain_cache.json)
  2. YC             Y Combinator companies tagged AI / ML / LLM / … (yc-oss open API)
  3. .ai sites      every .ai domain with real visitors in public "top sites" lists:
                    Chrome UX Report top 1M, worldwide and per country (238 lists),
                    Tranco top 1M, Cisco Umbrella top 1M. Ordered by popularity.
  4. AI names       domains in those same lists whose name has an AI word in it
                    (gpt, llm, openai, neural, genai, -ai-, chatbot, …)
  5. web graph      if the list is still short: .ai and AI-named domains from Common
                    Crawl's web graph (sites other websites link to), most linked first

Not every .ai site is about AI (.ai is also Anguilla's country domain), but most are.
Domains with adult-content words in their name are left out, and so is anything in
targets/blocklist.txt (one domain per line): put a site there to stop the bots visiting it.
"""

import argparse
import csv
import gzip
import io
import json
import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CRUX = "https://raw.githubusercontent.com/zakird/crux-top-lists/main/data"
SOURCES = {
    "crux_global.csv.gz": f"{CRUX}/global/current.csv.gz",
    "tranco.zip": "https://tranco-list.eu/top-1m.csv.zip",
    "umbrella.zip": "https://s3-us-west-1.amazonaws.com/umbrella-static/top-1m.csv.zip",
    "yc_all.json": "https://yc-oss.github.io/api/companies/all.json",
}
CRUX_MONTH = "202611"

AI_TOKENS = {"ai", "gpt", "llm", "llms", "genai", "agi", "nlp", "neural", "chatbot", "chatgpt",
             "openai", "copilot", "aiagent", "aiagents"}
AI_STRONG = re.compile(r"gpt|openai|neural|genai|deepseek|midjourney|machinelearning|"
                       r"artificialintelligence|chatbot")
ADULT = re.compile(r"porn|sex|nsfw|naked|nude|hentai|xxx|adult|onlyfans|escort|fetish|erotic|"
                   r"camgirl|milf|boob|hookup|lewd|strip|18plus|xvideo|jav")
NOT_SITES = {"com.ai", "net.ai", "org.ai", "off.ai", "gov.ai", "edu.ai"}
YC_TAGS = {"artificial intelligence", "ai", "machine learning", "generative ai", "ai assistant",
           "llm", "deep learning", "computer vision", "nlp", "conversational ai", "aiops", "robotics"}


def base(host):
    """https://app.example.ai/x → example.ai  (keeps example.co.uk whole)"""
    h = re.sub(r"^https?://", "", str(host).lower().strip()).split("/")[0].split(":")[0].rstrip(".")
    h = h.removeprefix("www.")
    p = h.split(".")
    if len(p) < 2 or not all(p):
        return ""
    if len(p) >= 3 and p[-2] in ("co", "com", "org", "net", "ac") and len(p[-1]) == 2:
        return ".".join(p[-3:])
    return ".".join(p[-2:])


def ai_kind(domain):
    if domain.endswith(".ai"):
        return "tld"
    label, tld = domain.split(".")[0], domain.rsplit(".", 1)[-1]
    tokens = set(label.split("-")) & AI_TOKENS
    if tld == "jp" and tokens == {"ai"}:
        return None                       # in Japanese names "ai" usually means 愛 (love)
    if tokens or AI_STRONG.search(label) or any(t.startswith("llm") for t in label.split("-")):
        return "word"
    return None


def fetch(cache, name, url):
    path = cache / name
    if not path.exists() or path.stat().st_size < 1000:
        print(f"  downloading {url}", flush=True)
        # curl, not urllib: the python.org Python on a Mac often has no certificates set up
        subprocess.run(["curl", "-sSfL", "-m", "600", "-o", str(path), url], check=True)
    return path


def web_graph(cache, release, known, want):
    """AI-looking domains from Common Crawl's web graph, best linked first, as (rank, domain).
    The 2.5 GB file is streamed and we stop once we have enough; what was found is saved
    in the cache, so the next run doesn't need to stream again."""
    saved = cache / f"{release}-ai.tsv"
    if saved.exists():
        rows = [l.split("\t") for l in saved.read_text().splitlines() if "\t" in l]
        if sum(d not in known for _, d in rows) >= want:
            return [(int(r), d) for r, d in rows]
    url = (f"https://data.commoncrawl.org/projects/hyperlinkgraph/{release}/domain/"
           f"{release}-domain-ranks.txt.gz")
    found = []
    for attempt in range(6):
        print(f"  streaming {url}" + (f" (try {attempt + 1})" if attempt else ""), flush=True)
        found, new = [], 0
        proc = subprocess.Popen(["curl", "-sSfL", url], stdout=subprocess.PIPE)
        try:
            with gzip.GzipFile(fileobj=proc.stdout) as gz:
                for rank, line in enumerate(io.TextIOWrapper(gz, encoding="utf-8", errors="replace")):
                    parts = line.split("\t")   # harmonic pos, value, pagerank pos, value, reversed domain, hosts
                    if line.startswith("#") or len(parts) < 5:
                        continue
                    domain = base(".".join(reversed(parts[4].split("."))))
                    if domain and ai_kind(domain):
                        found.append((rank, domain))
                        new += domain not in known
                        if len(found) % 5000 == 0:
                            print(f"  … {len(found):,} AI domains ({new:,} new) in the first {rank:,}", flush=True)
                        if new >= want:
                            break
        except (OSError, EOFError) as err:
            print(f"  stream broke: {err}", flush=True)
        finally:
            proc.kill()
            proc.wait()
        if new >= want or proc.returncode == 0:
            break
        time.sleep(20 * (attempt + 1))            # the server asks us to slow down (503)
    if found:
        saved.write_text("".join(f"{r}\t{d}\n" for r, d in found))
    return found


def ranked_lists(cache):
    """Yield (source, rank, domain) from every top-sites list."""
    with gzip.open(fetch(cache, "crux_global.csv.gz", SOURCES["crux_global.csv.gz"]), "rt") as f:
        for row in csv.DictReader(f):
            yield "crux", int(row["rank"]), base(row["origin"])
    for name, label in (("tranco.zip", "tranco"), ("umbrella.zip", "umbrella")):
        with zipfile.ZipFile(fetch(cache, name, SOURCES[name])) as z:
            for line in z.read(z.namelist()[0]).decode().splitlines():
                rank, _, host = line.partition(",")
                if host:
                    yield label, int(rank), base(host)
    countries = json.loads(fetch(cache, "countries.json",
                                 "https://api.github.com/repos/zakird/crux-top-lists/contents/data/country").read_text())
    for c in countries:
        cc = c["name"]
        try:
            path = fetch(cache / "crux_country", f"{cc}.csv.gz", f"{CRUX}/country/{cc}/{CRUX_MONTH}.csv.gz")
            with gzip.open(path, "rt") as f:
                for row in csv.DictReader(f):
                    # a site popular in one country ranks behind the same rank worldwide
                    yield f"crux-{cc}", int(row["rank"]) * 10, base(row["origin"])
        except (OSError, EOFError, KeyError, csv.Error, subprocess.CalledProcessError) as err:
            print(f"  skipped country list {cc}: {err}", file=sys.stderr)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=47_400)
    ap.add_argument("--sf-ai-map", default=str(HERE.parent.parent / "sf-ai-map"),
                    help="folder of the sf-ai-map project (its domain_cache.json comes first)")
    ap.add_argument("--cache", default=str(HERE / ".cache"), help="where downloads are kept")
    ap.add_argument("--out", default=str(HERE / "sites.txt"))
    ap.add_argument("--web-graph", default="cc-main-2026-sep-oct-nov",
                    help="Common Crawl web graph release to fill up from ('' to skip)")
    args = ap.parse_args()
    cache = Path(args.cache)
    (cache / "crux_country").mkdir(parents=True, exist_ok=True)

    blocked = set(NOT_SITES)
    blocklist = HERE / "blocklist.txt"
    if blocklist.exists():
        blocked |= {base(l) for l in blocklist.read_text().splitlines() if l.strip() and not l.startswith("#")}

    tiers = {1: {}, 2: {}, 3: {}, 4: {}}             # domain → best rank within its tier

    def add(tier, domain, rank=0):
        if not domain or domain in blocked or ADULT.search(domain):
            return
        if any(domain in tiers[t] for t in tiers if t < tier):
            return
        if rank < tiers[tier].get(domain, 1 << 62):
            tiers[tier][domain] = rank

    cache_file = Path(args.sf_ai_map) / "domain_cache.json"
    if cache_file.exists():
        for i, domain in enumerate(json.loads(cache_file.read_text())):
            add(1, base(domain), i)
    print(f"1 sf-ai-map   {len(tiers[1]):>6}", flush=True)

    yc = json.loads(fetch(cache, "yc_all.json", SOURCES["yc_all.json"]).read_text())
    for c in yc:
        text = f"{c.get('one_liner') or ''} {(c.get('long_description') or '')[:400]}"
        tags = {t.lower() for t in c.get("tags") or []}
        if c.get("website") and (tags & YC_TAGS or re.search(r"\bAI\b|artificial intelligence|machine learning|LLM|GPT", text)):
            add(2, base(c["website"]), c.get("team_size") and -int(c["team_size"]) or 0)
    print(f"2 YC AI       {len(tiers[2]):>6}", flush=True)

    for source, rank, domain in ranked_lists(cache):
        kind = ai_kind(domain) if domain else None
        if kind == "tld":
            add(3, domain, rank)
        elif kind == "word":
            add(4, domain, rank)
    # a domain can reach tier 4 before tier 3 sees it; keep the best tier only
    for d in list(tiers[4]):
        if d in tiers[3]:
            del tiers[4][d]
    print(f"3 .ai sites   {len(tiers[3]):>6}\n4 AI names    {len(tiers[4]):>6}", flush=True)

    # 5. still short? Common Crawl's web graph: .ai and AI-named domains that other
    #    websites link to, most linked first, until the list is full
    tiers[5] = {}
    known = set().union(*(tiers[t] for t in (1, 2, 3, 4)))
    missing = args.limit - len(known)
    if missing > 0 and args.web_graph:
        for rank, domain in web_graph(cache, args.web_graph, known, missing + 300):
            if domain not in known:
                add(5, domain, rank)
                if len(tiers[5]) >= missing:
                    break
    print(f"5 web graph   {len(tiers[5]):>6}", flush=True)

    sites = []
    for t in (1, 2, 3, 4, 5):
        sites += sorted(tiers[t], key=lambda d: (tiers[t][d], d))
    seen, unique = set(), []
    for d in sites:
        if d not in seen:
            seen.add(d)
            unique.append(d)
    unique = unique[: args.limit]
    Path(args.out).write_text(
        f"# FIFO (600) targets: {len(unique)} AI websites, made by targets/build_sites.py\n"
        + "\n".join(unique) + "\n")
    print(f"wrote {len(unique)} sites to {args.out}")


if __name__ == "__main__":
    main()
