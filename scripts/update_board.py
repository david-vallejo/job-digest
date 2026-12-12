#!/usr/bin/env python3
"""Add new matching remote jobs to jobs.json.

Runs in GitHub Actions after fetch_jobs.py. It reads free public job APIs and
feeds (no keys needed), plus feeds/google_jobs.json and feeds/indeed.json when
fetch_jobs.py wrote them, keeps the jobs that match David's roles and can be
done remotely from Colombia, and appends the ones not already on the board.

Every source is optional: a source that fails is logged in feeds/board_run.json
and the others still run. Existing entries in jobs.json are never changed.
"""
import datetime
import html
import json
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
JOBS = os.path.join(ROOT, "jobs.json")
FEEDS = os.path.join(ROOT, "feeds")
UA = "job-digest-board/1.0 (personal job board; github.com/david-vallejo/job-digest)"

NOW = datetime.datetime.now(datetime.timezone.utc)
BOGOTA = datetime.timezone(datetime.timedelta(hours=-5))
# "added" is the date of the 6am Bogota digest email that will list the job:
# runs before 6am count for today's email, later runs for tomorrow's.
_local = NOW.astimezone(BOGOTA)
TODAY = (_local if _local.hour < 6 else _local + datetime.timedelta(days=1)).strftime("%Y-%m-%d")
MAX_AGE_DAYS = 14
MAX_NEW_PER_RUN = 25

# ---------------------------------------------------------------- matching

ROLE = re.compile(
    r"web\s*(developer|dev\b|designer|design|manager|master|engineer|producer|specialist)"
    r"|website|front[\s-]?end|frontend|ui\s*(developer|engineer)|wordpress|woocommerce|"
    r"shopify|webflow|squarespace|hubspot|html|email\s*(developer|designer)|"
    r"e-?commerce\s*(manager|developer|specialist|lead|coordinator|operations)|"
    r"landing\s*page|vibe\s*cod|\bcro\b|conversion\s*rate",
    re.I)
EXCLUDE_TITLE = re.compile(
    r"\b(principal|staff|director|vp|vice president|head of|architect|"
    r"android|ios|mobile|devops|sre|data (engineer|scientist|analyst)|"
    r"machine learning|ml engineer|java\b|\.net|c#|golang|rust|php laravel|"
    r"backend only|sales|recruiter|account executive|teacher|tutor|trainer)\b",
    re.I)
SKILL = re.compile(r"wordpress|woocommerce|shopify|hubspot|html|css|javascript|"
                   r"e-?commerce|web design|squarespace|webflow|figma|email", re.I)

OK_REGION = re.compile(
    r"worldwide|anywhere|global|remote$|^remote\b(?!.*(only|based))|americas|"
    r"latam|latin america|south america|north america|colombia|\bus\b|u\.s\.|usa|"
    r"united states|utc-?5|est\b|eastern time|cst|pst",
    re.I)
BAD_REGION = re.compile(
    r"europe|emea|\beu\b|uk\b|united kingdom|germany|france|spain|portugal|"
    r"netherlands|poland|ireland|india|pakistan|philippines|asia|apac|australia|"
    r"new zealand|africa|nigeria|kenya|canada only|israel|turkey|ukraine|romania",
    re.I)


def region_label(loc):
    loc = (loc or "").strip()
    if not loc or loc.lower() in ("remote", "remote job", "100% remote"):
        return "Remote - check region", 0
    if re.search(r"latam|latin america|south america|colombia", loc, re.I):
        return "Remote - LATAM (" + loc[:60] + ")", 3
    if re.search(r"worldwide|anywhere|global", loc, re.I):
        return "Remote - Worldwide", 3
    if OK_REGION.search(loc):
        if re.search(r"\bus\b|u\.s\.|usa|united states", loc, re.I):
            return "Remote - US (" + loc[:60] + ")", 2
        return "Remote - " + loc[:70], 2
    if BAD_REGION.search(loc) or re.search(r"[a-z]", loc, re.I):
        # a named place that isn't the US, LATAM or worldwide
        return None, 0
    return "Remote - check region", 0


def matches(title):
    return bool(ROLE.search(title or "")) and not EXCLUDE_TITLE.search(title or "")


CORE_TITLE = re.compile(r"wordpress|woocommerce|shopify|web\s*(developer|designer|manager|master)|"
                        r"website|html|email|e-?commerce|squarespace|webflow|hubspot", re.I)


def score(job_text, region_pts, title=""):
    s = region_pts
    if CORE_TITLE.search(title):
        s += 5
    s += 2 * len(set(m.lower() for m in SKILL.findall(job_text)))
    if re.search(r"junior|jr\.?|entry|mid", job_text, re.I):
        s += 1
    return s


def clean(text, n=300):
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(text or "")))
    return re.sub(r"\s+", " ", text).strip()[:n]


def pay_text(lo, hi, cur="USD"):
    try:
        lo, hi = int(float(lo or 0)), int(float(hi or 0))
    except (TypeError, ValueError):
        return "not listed"
    if lo and hi:
        return f"{cur} {lo:,}-{hi:,}"
    if lo or hi:
        return f"{cur} {max(lo, hi):,}"
    return "not listed"


# ---------------------------------------------------------------- fetching

def get(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def get_json(url):
    return json.loads(get(url).decode("utf-8"))


def parse_date(v):
    if v in (None, ""):
        return None
    try:
        if isinstance(v, (int, float)) or str(v).isdigit():
            v = float(v)
            if v > 1e12:
                v /= 1000
            return datetime.datetime.fromtimestamp(v, datetime.timezone.utc)
        s = str(v).strip().replace("Z", "+00:00")
        try:
            d = datetime.datetime.fromisoformat(s.replace(" ", "T", 1))
        except ValueError:
            from email.utils import parsedate_to_datetime
            d = parsedate_to_datetime(s)
        if d.tzinfo is None:
            d = d.replace(tzinfo=datetime.timezone.utc)
        return d
    except Exception:  # noqa: BLE001
        return None


def strip_tracking(url):
    url = str(url or "").strip()
    try:
        parts = urllib.parse.urlsplit(url)
        q = [(k, v) for k, v in urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_")]
        return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(q)))
    except ValueError:
        return url


def item(source, title, company, url, location, posted, pay, text):
    return {"source": source, "title": clean(title, 140), "company": clean(company, 80),
            "url": strip_tracking(url), "location": clean(location, 120),
            "posted_dt": parse_date(posted), "pay": pay or "not listed",
            "text": clean(title, 140) + " " + clean(text, 1500)}


def src_remotive():
    # Remotive asks API users to keep requests few: at most once every 6 hours.
    last = PREV.get("remotive_at")
    if last and NOW - (parse_date(last) or NOW) < datetime.timedelta(hours=6):
        raise RuntimeError("skipped: fetched within the last 6 hours")
    PREV["remotive_at"] = NOW.strftime("%Y-%m-%dT%H:%M:%SZ")
    out = []
    data = get_json("https://remotive.com/api/remote-jobs?category=software-dev&limit=300")
    if True:
        for j in data.get("jobs", []):
            out.append(item("Remotive", j.get("title"), j.get("company_name"), j.get("url"),
                            j.get("candidate_required_location"), j.get("publication_date"),
                            clean(j.get("salary"), 60) or "not listed",
                            " ".join(j.get("tags") or []) + " " + str(j.get("description", ""))))
    return out


def src_remoteok():
    out = []
    data = get_json("https://remoteok.com/api")
    for j in data:
        if not isinstance(j, dict) or not j.get("position"):
            continue
        out.append(item("Remote OK", j.get("position"), j.get("company"),
                        j.get("url") or j.get("apply_url"), j.get("location"),
                        j.get("epoch") or j.get("date"),
                        pay_text(j.get("salary_min"), j.get("salary_max")),
                        " ".join(j.get("tags") or []) + " " + str(j.get("description", ""))))
    return out


def src_himalayas():
    out = []
    try:
        for q in ["wordpress", "web developer", "front end", "shopify", "web designer"]:
            data = get_json("https://himalayas.app/jobs/api/search?q=" + urllib.parse.quote(q))
            for j in data.get("jobs", []):
                out.append(himalayas_item(j))
        if out:
            return out
    except Exception:  # noqa: BLE001
        out = []
    for offset in range(0, 200, 20):
        data = get_json(f"https://himalayas.app/jobs/api?limit=20&offset={offset}")
        jobs = data.get("jobs", [])
        for j in jobs:
            out.append(himalayas_item(j))
        if len(jobs) < 20:
            break
    return out


def himalayas_item(j):
    locs = j.get("locationRestrictions") or []
    loc = ", ".join(l if isinstance(l, str) else str(l.get("name", "")) for l in locs) or "Worldwide"
    return item("Himalayas", j.get("title"), j.get("companyName"),
                j.get("applicationLink") or j.get("guid"), loc, j.get("pubDate"),
                pay_text(j.get("minSalary"), j.get("maxSalary"), j.get("currency") or "USD"),
                " ".join(map(str, j.get("categories") or [])) + " " + str(j.get("excerpt", "")))


def src_wwr():
    out = []
    for cat in ["remote-front-end-programming-jobs", "remote-full-stack-programming-jobs",
                "remote-design-jobs"]:
        root = ET.fromstring(get(f"https://weworkremotely.com/categories/{cat}.rss"))
        for it in root.iter("item"):
            raw = it.findtext("title") or ""
            company, _, title = raw.partition(":")
            if not title:
                company, title = "", raw
            out.append(item("We Work Remotely", title, company, it.findtext("link"),
                            it.findtext("region") or "", it.findtext("pubDate"), "not listed",
                            it.findtext("description") or ""))
    return out


def src_jobicy():
    out = []
    for tag in ["wordpress", "frontend", "shopify", "web-design", "html"]:
        data = get_json("https://jobicy.com/api/v2/remote-jobs?count=50&tag=" + tag)
        for j in data.get("jobs", []):
            out.append(item("Jobicy", j.get("jobTitle"), j.get("companyName"), j.get("url"),
                            j.get("jobGeo"), j.get("pubDate"),
                            pay_text(j.get("annualSalaryMin"), j.get("annualSalaryMax"),
                                     j.get("salaryCurrency") or "USD"),
                            str(j.get("jobExcerpt", "")) + " " + " ".join(map(str, j.get("jobIndustry") or []))))
    return out


def src_feed(name, label):
    path = os.path.join(FEEDS, name)
    if not os.path.exists(path):
        return []
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    fetched = parse_date(data.get("fetched_at"))
    if not fetched or NOW - fetched > datetime.timedelta(hours=36):
        return []
    out = []
    for j in data.get("jobs", []):
        posted = j.get("posted") or ""
        m = re.search(r"(\d+)\s*(hour|day)", str(posted))
        dt = NOW
        if m:
            dt = NOW - datetime.timedelta(**{m.group(2) + "s": int(m.group(1))})
        it = item(label, j.get("title"), j.get("company"), j.get("url"),
                  j.get("location") or ("Remote" if j.get("remote") else ""), None,
                  j.get("pay") or "not listed", j.get("snippet", ""))
        it["posted_dt"] = dt
        out.append(it)
    return out


SOURCES = [
    ("Google Jobs", lambda: src_feed("google_jobs.json", "Google Jobs")),
    ("Indeed", lambda: src_feed("indeed.json", "Indeed")),
    ("Remotive", src_remotive),
    ("Remote OK", src_remoteok),
    ("Himalayas", src_himalayas),
    ("We Work Remotely", src_wwr),
    ("Jobicy", src_jobicy),
]


# ---------------------------------------------------------------- main

def key(title, company):
    return (re.sub(r"\W+", " ", (title or "").lower()).strip(),
            re.sub(r"\W+", " ", (company or "").lower()).strip())


RUN_LOG = os.path.join(FEEDS, "board_run.json")
try:
    with open(RUN_LOG, encoding="utf-8") as _f:
        PREV = json.load(_f)
except Exception:  # noqa: BLE001
    PREV = {}


def main():
    with open(JOBS, encoding="utf-8") as f:
        board = json.load(f)
    seen_urls = {j.get("url") for j in board}
    seen_keys = {key(j.get("title"), j.get("company")) for j in board}

    log = {"ran_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"), "sources": {}, "added": 0}
    candidates = []
    for name, fn in SOURCES:
        try:
            got = fn()
            kept = 0
            for it in got:
                if not it["url"].startswith(("https://", "http://")) or not it["title"]:
                    continue
                if not matches(it["title"]):
                    continue
                if it["posted_dt"] and NOW - it["posted_dt"] > datetime.timedelta(days=MAX_AGE_DAYS):
                    continue
                label, pts = region_label(it["location"])
                if label is None:
                    continue
                it["remote"], it["score"] = label, score(it["text"], pts, it["title"])
                candidates.append(it)
                kept += 1
            log["sources"][name] = {"fetched": len(got), "matched": kept}
        except Exception as e:  # noqa: BLE001
            log["sources"][name] = {"error": f"{type(e).__name__}: {str(e)[:150]}"}
        print(name, log["sources"][name])

    candidates.sort(key=lambda c: (-c["score"], -(c["posted_dt"] or NOW).timestamp()))
    new, per_source = [], {}
    for c in candidates:
        k = key(c["title"], c["company"])
        if c["url"] in seen_urls or k in seen_keys:
            continue
        if per_source.get(c["source"], 0) >= 10 or len(new) >= MAX_NEW_PER_RUN:
            continue
        seen_urls.add(c["url"])
        seen_keys.add(k)
        per_source[c["source"]] = per_source.get(c["source"], 0) + 1
        skills = sorted(set(m.lower() for m in SKILL.findall(c["text"])))
        fit = ("Mentions " + ", ".join(skills[:4]) + "." if skills else "Title matches your roles.")
        if "check region" in c["remote"]:
            fit += " Check the region before applying."
        tags = [c["source"]]
        for t, rx in [("WordPress", r"wordpress|woocommerce"), ("Ecommerce", r"shopify|e-?commerce"),
                      ("Front end", r"front[\s-]?end|frontend|javascript"), ("Design", r"design"),
                      ("Email", r"email|hubspot")]:
            if len(tags) < 3 and re.search(rx, c["text"], re.I):
                tags.append(t)
        new.append({
            "title": c["title"], "company": c["company"] or "not listed", "url": c["url"],
            "remote": c["remote"], "pay": c["pay"],
            "posted": c["posted_dt"].astimezone(BOGOTA).strftime("%Y-%m-%d") if c["posted_dt"] else "date not shown",
            "added": TODAY, "added_at": NOW.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "fit": fit, "tags": tags,
        })

    log["added"] = len(new)
    log["remotive_at"] = PREV.get("remotive_at")
    # keep a short history so it is easy to see when the scheduled runs happen
    history = (PREV.get("history") or [])[-47:]
    history.append({"ran_at": log["ran_at"], "event": os.environ.get("GITHUB_EVENT_NAME", "local"),
                    "added": len(new), "digest_date": TODAY})
    log["history"] = history
    with open(RUN_LOG, "w", encoding="utf-8") as f:
        json.dump(log, f, indent=1)
        f.write("\n")
    if new:
        board.extend(new)
        with open(JOBS, "w", encoding="utf-8") as f:
            json.dump(board, f, indent=1, ensure_ascii=False)
            f.write("\n")
    print(f"added {len(new)} jobs for {TODAY}")


if __name__ == "__main__":
    sys.exit(main())
