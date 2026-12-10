#!/usr/bin/env python3
"""Daily DevOps job digest for Hamid. Runs on GitHub Actions, emails new matches.

Order of priority in the email:
  Tier 1: Islamabad / Rawalpindi / Lahore (onsite, hybrid, remote)
  Tier 2: Pakistan remote (Karachi, Peshawar, Multan, Bahawalpur, or Pakistan-wide)
  Tier 3: Worldwide remote that explicitly allows Pakistan / worldwide / Asia
  Tier 4: Remote with unclear location rules (verify before applying)
"""
import os, re, json, sys, html, smtplib, datetime
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
import feedparser

UA = {"User-Agent": "Mozilla/5.0 (personal job digest)"}
SEEN_FILE = "seen.json"
MAIL_TO = os.environ.get("MAIL_TO", "hamid.ciit.09@gmail.com")
MAIL_FROM = os.environ.get("MAIL_FROM", MAIL_TO)
MIN_SCORE = 3

# ---- Resume-based keyword weights -------------------------------------------
KW = {
    "devops": 3, "kubernetes": 3, "eks": 3, "terraform": 3, "aws": 3,
    "argocd": 3, "gitops": 3, "ansible": 2, "docker": 2, "ci/cd": 2,
    "jenkins": 2, "github actions": 2, "helm": 2, "prometheus": 2,
    "grafana": 2, "linux": 2, "sre": 2, "site reliability": 2,
    "python": 1, "bash": 1, "cloudwatch": 1, "elk": 1, "iac": 1,
}
TITLE_OK = re.compile(
    r"devops|sre\b|site reliability|cloud|platform engineer|infrastructure|"
    r"kubernetes|release engineer|systems engineer|production engineer", re.I)
TITLE_BAD = re.compile(
    r"intern\b|internship|director|head of|\bvp\b|principal|\bstaff\b|manager|"
    r"sales|marketing|recruit", re.I)

PK_TIER1 = ("islamabad", "rawalpindi", "lahore")
PK_TIER2 = ("karachi", "peshawar", "multan", "bahawalpur")
POSITIVE_LOC = ("worldwide", "anywhere", "global", "pakistan", "asia", "apac",
                "south asia", "international", "any location")
STRONG_NEG_DESC = re.compile(
    r"must (be located|reside|live) in|us citizens? only|authorized to work in the|"
    r"work authorization in the (us|united states|eu|uk)|"
    r"only (considering|accepting) (candidates|applicants) (from|in)", re.I)

# Google Jobs queries via SerpAPI (3 per day ~ 90/month fits the free tier)
SERP_QUERIES = [
    ("DevOps Engineer", "Islamabad, Pakistan"),
    ("DevOps Engineer", "Lahore, Pakistan"),
    ("DevOps Engineer remote", "Pakistan"),
]


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def job(title, company, location, url, source, desc="", remote=None):
    return dict(title=title or "", company=company or "", location=location or "",
                url=url or "", source=source, desc=strip_html(desc), remote=remote)


# ---- Sources ----------------------------------------------------------------
def fetch_remotive():
    r = requests.get("https://remotive.com/api/remote-jobs",
                     params={"category": "devops", "limit": 100}, headers=UA, timeout=60)
    return [job(j["title"], j["company_name"], j.get("candidate_required_location"),
                j["url"], "Remotive", j.get("description"), True)
            for j in r.json().get("jobs", [])]


def fetch_remoteok():
    r = requests.get("https://remoteok.com/api", headers=UA, timeout=60)
    return [job(j.get("position"), j.get("company"), j.get("location"),
                j.get("url"), "RemoteOK", j.get("description"), True)
            for j in r.json()[1:] if isinstance(j, dict)]


def fetch_wwr():
    out = []
    for feed in ("remote-devops-sysadmin-jobs",):
        d = feedparser.parse(f"https://weworkremotely.com/categories/{feed}.rss")
        for e in d.entries:
            company, _, title = e.get("title", "").partition(": ")
            out.append(job(title or company, company if title else "",
                           e.get("region", ""), e.get("link"),
                           "WeWorkRemotely", e.get("summary"), True))
    return out


def fetch_jobicy():
    r = requests.get("https://jobicy.com/api/v2/remote-jobs",
                     params={"count": 50, "tag": "devops"}, headers=UA, timeout=60)
    return [job(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"),
                j.get("url"), "Jobicy", j.get("jobDescription"), True)
            for j in r.json().get("jobs", [])]


def fetch_serp():
    key = os.environ.get("SERPAPI_KEY")
    if not key:
        return []
    out = []
    for q, loc in SERP_QUERIES:
        r = requests.get("https://serpapi.com/search.json", timeout=60, params={
            "engine": "google_jobs", "q": q, "location": loc, "gl": "pk",
            "hl": "en", "chips": "date_posted:3days", "api_key": key})
        for j in r.json().get("jobs_results", []):
            opts = j.get("apply_options") or []
            url = opts[0]["link"] if opts else j.get("share_link", "")
            ext = j.get("detected_extensions", {})
            out.append(job(j.get("title"), j.get("company_name"), j.get("location"),
                           url, "Google Jobs / " + (j.get("via") or "").replace("via ", ""),
                           j.get("description"), bool(ext.get("work_from_home"))))
    return out


# ---- Classification ---------------------------------------------------------
def classify(j):
    """Return (tier, label) or None to drop."""
    loc = j["location"].lower()
    text = f'{j["title"]} {loc}'.lower()
    is_remote = bool(j["remote"]) or "remote" in text or "work from home" in text

    if j["source"].startswith("Google"):
        if any(c in loc for c in PK_TIER1):
            return 1, "Pakistan: " + j["location"]
        if any(c in loc for c in PK_TIER2):
            return (2, "Pakistan remote") if is_remote else None
        if "pakistan" in loc:
            return 2, "Pakistan (verify city / remote)"
        if is_remote and loc in ("", "anywhere"):
            return 4, "Remote (verify eligibility)"
        return None

    # Remote feeds: need explicit worldwide/Pakistan/Asia, or unclear -> verify
    if any(p in loc for p in POSITIVE_LOC):
        return 3, "Remote: " + (j["location"] or "worldwide")
    if loc in ("", "remote", "remote work"):
        if STRONG_NEG_DESC.search(j["desc"]):
            return None
        return 4, "Remote (verify eligibility)"
    return None  # restricted to specific countries/regions


def score_job(j):
    text = f'{j["title"]} {j["desc"]}'.lower()
    s = sum(w for k, w in KW.items() if re.search(r"\b" + re.escape(k) + r"\b", text))
    if re.search(r"devops|sre|site reliability|cloud", j["title"], re.I):
        s += 3
    return s


# ---- Output -----------------------------------------------------------------
def build_email(rows):
    today = datetime.date.today().isoformat()
    if not rows:
        return f"Job digest {today}: no new matches", "<p>No new matching jobs today.</p>"
    tier_names = {1: "Tier 1 - Islamabad / Rawalpindi / Lahore",
                  2: "Tier 2 - Pakistan remote",
                  3: "Tier 3 - Worldwide remote (Pakistan/worldwide/Asia allowed)",
                  4: "Tier 4 - Remote, eligibility unclear (verify)"}
    parts = [f"<h2>New DevOps jobs - {today}</h2>"]
    for t in (1, 2, 3, 4):
        group = [r for r in rows if r["tier"] == t]
        if not group:
            continue
        parts.append(f"<h3>{tier_names[t]} ({len(group)})</h3>"
                     "<table border='1' cellpadding='6' cellspacing='0' "
                     "style='border-collapse:collapse;font-family:Arial;font-size:13px'>"
                     "<tr><th>Title</th><th>Company</th><th>Location</th>"
                     "<th>Source</th><th>Match</th><th>Apply</th></tr>")
        for r in group:
            parts.append(
                f"<tr><td>{html.escape(r['title'])}</td>"
                f"<td>{html.escape(r['company'])}</td>"
                f"<td>{html.escape(r['label'])}</td>"
                f"<td>{html.escape(r['source'])}</td>"
                f"<td>{r['score']}</td>"
                f"<td><a href='{html.escape(r['url'])}'>Open</a></td></tr>")
        parts.append("</table>")
    parts.append("<p style='color:#666;font-size:12px'>Always confirm the posting on the "
                 "official page and read the eligibility line before applying.</p>")
    return f"Job digest {today}: {len(rows)} new matches", "".join(parts)


def send_mail(subject, body_html):
    pwd = os.environ.get("GMAIL_APP_PASSWORD")
    if not pwd:
        print("GMAIL_APP_PASSWORD not set; printing instead.\n", subject)
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, MAIL_FROM, MAIL_TO
    msg.attach(MIMEText(body_html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(MAIL_FROM, pwd)
        s.sendmail(MAIL_FROM, [MAIL_TO], msg.as_string())


def main():
    try:
        seen = json.load(open(SEEN_FILE))
    except Exception:
        seen = []
    seen_set = set(seen)

    jobs = []
    for f in (fetch_remotive, fetch_remoteok, fetch_wwr, fetch_jobicy, fetch_serp):
        try:
            got = f()
            print(f"{f.__name__}: {len(got)} jobs")
            jobs += got
        except Exception as e:
            print(f"{f.__name__} failed: {e}", file=sys.stderr)

    rows, batch = [], set()
    for j in jobs:
        url = j["url"]
        if not url or url in seen_set or url in batch:
            continue
        if not TITLE_OK.search(j["title"]) or TITLE_BAD.search(j["title"]):
            continue
        c = classify(j)
        if not c:
            continue
        sc = score_job(j)
        if sc < MIN_SCORE:
            continue
        batch.add(url)
        rows.append(dict(j, tier=c[0], label=c[1], score=sc))

    rows.sort(key=lambda r: (r["tier"], -r["score"]))
    subject, body = build_email(rows)
    send_mail(subject, body)

    seen = (seen + [r["url"] for r in rows])[-5000:]
    json.dump(seen, open(SEEN_FILE, "w"), indent=0)
    print(f"Sent {len(rows)} new jobs")


if __name__ == "__main__":
    main()
