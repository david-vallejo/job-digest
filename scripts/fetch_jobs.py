#!/usr/bin/env python3
"""Fetch raw job listings from paid APIs into feeds/*.json.

Runs in GitHub Actions. Keys come from repository secrets:
  SERPAPI_KEY  - SerpApi (Google Jobs)
  APIFY_TOKEN  - Apify (Indeed scraper actor)
A source with no key is skipped. Nothing here decides which jobs go on the
board; the morning search reads these feeds and picks from them.
"""
import datetime
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FEEDS = os.path.join(ROOT, "feeds")
NOW = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url, data=None, headers=None, timeout=280):
    req = urllib.request.Request(url, data=data, headers=headers or {})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8"))


def first(d, *keys):
    for k in keys:
        v = d.get(k)
        if v:
            return v
    return ""


def write(name, items, errors):
    seen, out = set(), []
    for it in items:
        key = it.get("url") or (it.get("title"), it.get("company"))
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    path = os.path.join(FEEDS, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"fetched_at": NOW, "count": len(out), "errors": errors, "jobs": out},
                  f, indent=1, ensure_ascii=False)
        f.write("\n")
    print(f"{name}: {len(out)} jobs, {len(errors)} errors")


def google_jobs(cfg):
    key = os.environ.get("SERPAPI_KEY", "").strip()
    if not key:
        print("google_jobs: SERPAPI_KEY not set, skipped")
        return
    items, errors = [], []
    for q in cfg.get("queries", []):
        params = {"engine": "google_jobs", "q": q, "hl": cfg.get("hl", "en"),
                  "gl": cfg.get("gl", "us"), "api_key": key}
        try:
            data = http_json("https://serpapi.com/search.json?" + urllib.parse.urlencode(params))
        except urllib.error.HTTPError as e:
            errors.append(f"{q}: HTTP {e.code}")
            continue
        except Exception as e:  # noqa: BLE001
            errors.append(f"{q}: {type(e).__name__}")
            continue
        if data.get("error"):
            errors.append(f"{q}: {data['error']}")
        for j in data.get("jobs_results", []) or []:
            ext = j.get("detected_extensions") or {}
            apply = [a.get("link") for a in (j.get("apply_options") or []) if a.get("link")]
            items.append({
                "source": "google_jobs", "query": q,
                "title": j.get("title", ""), "company": j.get("company_name", ""),
                "location": j.get("location", ""), "via": j.get("via", ""),
                "posted": ext.get("posted_at", ""), "schedule": ext.get("schedule_type", ""),
                "remote": bool(ext.get("work_from_home")), "pay": ext.get("salary", ""),
                "url": apply[0] if apply else j.get("share_link", ""),
                "apply_links": apply[:5],
                "snippet": (j.get("description") or "")[:400],
            })
    write("google_jobs.json", items, errors)


def indeed(cfg):
    token = os.environ.get("APIFY_TOKEN", "").strip()
    if not token:
        print("indeed: APIFY_TOKEN not set, skipped")
        return
    actor = cfg.get("actor", "")
    field = cfg.get("query_field", "position")
    items, errors = [], []
    url = f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
    headers = {"Content-Type": "application/json", "Authorization": "Bearer " + token}
    for q in cfg.get("queries", []):
        body = dict(cfg.get("input", {}))
        body[field] = q
        try:
            data = http_json(url, data=json.dumps(body).encode("utf-8"), headers=headers)
        except urllib.error.HTTPError as e:
            errors.append(f"{q}: HTTP {e.code}")
            continue
        except Exception as e:  # noqa: BLE001
            errors.append(f"{q}: {type(e).__name__}")
            continue
        if not isinstance(data, list):
            errors.append(f"{q}: unexpected response")
            continue
        for j in data:
            if not isinstance(j, dict):
                continue
            items.append({
                "source": "indeed", "query": q,
                "title": first(j, "positionName", "title", "jobTitle"),
                "company": first(j, "company", "companyName"),
                "location": first(j, "location", "jobLocation"),
                "posted": str(first(j, "postedAt", "postingDateParsed", "datePosted", "age")),
                "pay": str(first(j, "salary", "salaryText")),
                "url": first(j, "externalApplyLink", "url", "jobUrl", "link"),
                "indeed_url": first(j, "url", "jobUrl", "link"),
                "snippet": str(first(j, "description", "descriptionText", "snippet"))[:400],
                "fields": sorted(j.keys())[:40],
            })
    write("indeed.json", items, errors)


def main():
    with open(os.path.join(FEEDS, "config.json"), encoding="utf-8") as f:
        cfg = json.load(f)
    google_jobs(cfg.get("google_jobs", {}))
    indeed(cfg.get("indeed", {}))


if __name__ == "__main__":
    sys.exit(main())
