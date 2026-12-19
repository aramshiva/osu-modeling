#!/usr/bin/env python3
"""
usage: python3 top_pp.py [username] [--mode (osu, taiko, fruits, mania)] [--count 200|-1|--all-pp] [--random]
"""

import argparse
import json
import os
import random
import re
import signal
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://osu.ppy.sh/api/v2"
TOKEN_URL = "https://osu.ppy.sh/oauth/token"
RANKED_STATUSES = {"ranked", "approved"}
CONVERTIBLE_FROM = "osu"
RANKING_PAGE_SIZE = 50
RANDOM_DEFAULT_TOP = 10000
NA = "NA" # when score has no play date


def post_json(url, payload):
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req) as r:
        return json.load(r)


def get_json(url, token, params=None, retries=4):
    if params:
        url = f"{url}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(
        url,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/json",
            "x-api-version": "20220705",
        },
    )
    for attempt in range(retries):
        try:
            with urllib.request.urlopen(req) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == retries - 1:
                raise
            time.sleep(2 ** attempt)


def get_token(client_id, client_secret):
    return post_json(
        TOKEN_URL,
        {
            "client_id": int(client_id),
            "client_secret": client_secret,
            "grant_type": "client_credentials",
            "scope": "public",
        },
    )["access_token"]


def fetch_user(token, user, mode):
    key = "id" if str(user).isdigit() else "username"
    return get_json(f"{API}/users/{urllib.parse.quote(str(user))}/{mode}", token, {"key": key})


def random_top_user(token, mode, top_n, rng):
    rank = rng.randint(1, top_n)
    page = (rank - 1) // RANKING_PAGE_SIZE + 1
    idx = (rank - 1) % RANKING_PAGE_SIZE
    data = get_json(f"{API}/rankings/{mode}/performance", token, {"page": page})
    ranking = data.get("ranking", [])
    if idx >= len(ranking):
        sys.exit(f"rankings page {page} has only {len(ranking)} entries; cannot reach rank {rank}")
    user = ranking[idx]["user"]
    return user["id"], user["username"], rank


def top_scores(token, user_id, mode, count):
    scores, offset = [], 0
    while count < 0 or len(scores) < count:
        limit = 100 if count < 0 else min(100, count - len(scores))
        page = get_json(
            f"{API}/users/{user_id}/scores/best",
            token,
            {"mode": mode, "limit": limit, "offset": offset},
        )
        if not page:
            break
        scores += page
        offset += len(page)
    return scores if count < 0 else scores[:count]


def played_maps(token, user_id, progress=True):
    maps, offset = [], 0
    while True:
        page = get_json(
            f"{API}/users/{user_id}/beatmapsets/most_played",
            token,
            {"limit": 100, "offset": offset},
        )
        if not page:
            break
        maps += page
        offset += len(page)
        if progress:
            print(f"\r  fetched {len(maps)} played maps...", end="", file=sys.stderr, flush=True)
    if progress and maps:
        print(file=sys.stderr)
    return maps


def summarize_maps(maps, mode):
    ranked = [m for m in maps if (m.get("beatmap") or {}).get("status") in RANKED_STATUSES]
    ranked_mode = [m for m in ranked if m["beatmap"].get("mode") == mode]
    return {
        "played_total": len(maps),
        "ranked_total": len(ranked),
        "ranked_mode": len(ranked_mode),
        "ranked_plays": sum(m["count"] for m in ranked),
    }


def candidate_maps(maps, mode, converts):
    out = []
    for m in maps:
        bm = m.get("beatmap") or {}
        if bm.get("status") not in RANKED_STATUSES:
            continue
        if bm.get("mode") == mode or (converts and mode != CONVERTIBLE_FROM
                                      and bm.get("mode") == CONVERTIBLE_FROM):
            out.append(bm["id"])
    return out


def play_date(score):
    ts = score.get("ended_at") or score.get("created_at")
    return ts[:10] if ts else NA


def best_entry(scores):
    with_pp = [s for s in scores if s.get("pp") is not None]
    if not with_pp:
        return None
    best = max(with_pp, key=lambda s: s["pp"])
    return [best["pp"], play_date(best)]


def load_cache(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_cache(path, cache):
    tmp = f"{path}.tmp"
    with open(tmp, "w") as f:
        json.dump(cache, f)
    os.replace(tmp, path)


def cache_current(v):
    return v is None or (isinstance(v, list) and len(v) == 2)


def best_pp_per_map(token, user_id, mode, beatmap_ids, cache_path, rps):
    cache = load_cache(cache_path)
    todo = [b for b in beatmap_ids if str(b) not in cache or not cache_current(cache[str(b)])]
    interval = 1.0 / rps if rps > 0 else 0
    done = len(beatmap_ids) - len(todo)

    interrupted = []
    signal.signal(signal.SIGINT, lambda *_: interrupted.append(True))

    try:
        for i, beatmap_id in enumerate(todo, 1):
            if interrupted:
                break
            started = time.monotonic()
            try:
                res = get_json(
                    f"{API}/beatmaps/{beatmap_id}/scores/users/{user_id}/all",
                    token,
                    {"ruleset": mode},
                )
                cache[str(beatmap_id)] = best_entry(res.get("scores", []))
            except urllib.error.HTTPError as e:
                if e.code in (404, 422):  # no score on this map, or not scoreable in this ruleset
                    cache[str(beatmap_id)] = None
                else:
                    raise
            if i % 50 == 0 or i == len(todo):
                save_cache(cache_path, cache)
                print(f"\r  {done + i}/{len(beatmap_ids)} maps checked...",
                      end="", file=sys.stderr, flush=True)
            elapsed = time.monotonic() - started
            if interval > elapsed:
                time.sleep(interval - elapsed)
    finally:
        save_cache(cache_path, cache)
        signal.signal(signal.SIGINT, signal.SIG_DFL)
        print(file=sys.stderr)

    if interrupted:
        print(f"interrupted; {len(cache)} maps cached in {cache_path}. Rerun to resume.",
              file=sys.stderr)

    rows = []
    for b in beatmap_ids:
        entry = cache.get(str(b))
        if isinstance(entry, list):
            rows.append((entry[0], entry[1]))
    return rows


def write_pp(path, rows):
    with open(path, "w") as f:
        f.write("x L date\n")
        for i, (pp, date) in enumerate(rows, 1):
            f.write(f"{i} {pp:.6f} {date}\n")


def print_user_stats(user, mode):
    st = user.get("statistics") or {}
    acc = st.get("hit_accuracy")
    play_secs = st.get("play_time") or 0
    print(f"--- stats: {user['username']} ({mode}) ---")
    print(f"  country:      {user.get('country_code') or 'n/a'}")
    print(f"  global rank:  #{st.get('global_rank') or 'n/a'}")
    print(f"  pp:           {st.get('pp') or 0:,.0f}")
    print(f"  accuracy:     {acc:.2f}%" if acc is not None else "  accuracy:     n/a")
    print(f"  play count:   {st.get('play_count') or 0:,}")
    print(f"  play time:    {play_secs // 3600}h {play_secs % 3600 // 60}m")


def main():
    p = argparse.ArgumentParser(description="Dump pp values for an osu! user.")
    p.add_argument("user", nargs="?", help="username or user id (omit when using --random)")
    p.add_argument("--mode", default="osu", choices=["osu", "taiko", "fruits", "mania"])
    p.add_argument("--random", nargs="?", type=int, const=RANDOM_DEFAULT_TOP, metavar="TOP_N",
                   help=f"pick a random player from the top TOP_N (default {RANDOM_DEFAULT_TOP}) "
                        "of the mode's pp rankings")
    p.add_argument("--seed", type=int, help="--random: seed the pick for a reproducible result")
    p.add_argument("--count", type=int, default=200,
                   help="how many scores to fetch; -1 for all available (default: 200)")
    p.add_argument("--out", help="output file (default: <username>.dat)")
    p.add_argument("--no-map-counts", action="store_true",
                   help="skip the ranked-maps-played count (it pages the whole play history)")
    p.add_argument("--all-pp", action="store_true",
                   help="ignore the 200 cap: query every ranked map in your play history")
    p.add_argument("--no-converts", action="store_true",
                   help="--all-pp: skip osu! maps played as converts in taiko/fruits/mania")
    p.add_argument("--rps", type=float, default=10.0,
                   help="--all-pp: requests per second (default: 5)")
    p.add_argument("--cache", help="--all-pp: cache file (default: .top_pp_<user>_<mode>.json)")
    args = p.parse_args()

    if args.random is None and not args.user:
        p.error("give a username or id, or use --random")
    if args.random is not None and args.user:
        p.error("use either a username or --random, not both")
    if args.random is not None and args.random < 1:
        p.error("--random TOP_N must be at least 1")

    client_id = os.environ.get("OSU_CLIENT_ID")
    client_secret = os.environ.get("OSU_CLIENT_SECRET")
    if not client_id or not client_secret:
        sys.exit("missing OSU_CLIENT_ID and OSU_CLIENT_SECRET")

    try:
        token = get_token(client_id, client_secret)

        if args.random is not None:
            rng = random.Random(args.seed)
            picked_id, _, rank = random_top_user(token, args.mode, args.random, rng)
            user = fetch_user(token, picked_id, args.mode)
            print(f"random pick: rank #{rank} in top {args.random} ({args.mode})")
        else:
            user = fetch_user(token, args.user, args.mode)

        user_id, username = user["id"], user["username"]
        print_user_stats(user, args.mode)

        maps = None
        if args.all_pp or not args.no_map_counts:
            maps = played_maps(token, user_id)
        stats = None if args.no_map_counts else summarize_maps(maps, args.mode)

        if args.all_pp:
            ids = candidate_maps(maps, args.mode, converts=not args.no_converts)
            cache_path = args.cache or f".top_pp_{user_id}_{args.mode}.json"
            print(f"checking {len(ids)} ranked maps at ~{args.rps}/s "
                  f"(cache: {cache_path}, ctrl-c to pause)", file=sys.stderr)
            rows = best_pp_per_map(token, user_id, args.mode, ids, cache_path, args.rps)
            scores = None
        else:
            scores = top_scores(token, user_id, args.mode, args.count)
            rows = [(s["pp"], play_date(s)) for s in scores if s.get("pp") is not None]
    except urllib.error.HTTPError as e:
        sys.exit(f"HTTP {e.code} from osu! API: {e.read().decode()[:500]}")

    out = args.out or f"{re.sub(r'[^A-Za-z0-9._-]', '_', username)}.dat"
    rows.sort(key=lambda r: r[0], reverse=True)
    write_pp(out, rows)
    print(f"{len(rows)} pp values written to {out}")
    if scores is not None and len(scores) == 200:
        print("limited @ 200, use --all-pp")

    if stats:
        print(f"maps played (all rulesets): {stats['played_total']}")
        print(f"  of those, ranked/approved: {stats['ranked_total']}")
        print(f"  ranked/approved, {args.mode} difficulties: {stats['ranked_mode']}")
        print(f"  total plays on ranked maps: {stats['ranked_plays']}")


if __name__ == "__main__":
    main()