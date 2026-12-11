#!/usr/bin/env python3
"""Job digest v2 for Hamid (DevOps / SRE / Cloud).

Changes from v1:
  - Only recent jobs (DAYS=1 or 3, set when you click Run workflow)
  - Google Jobs results are kept only if a TRUSTED apply link exists
    (LinkedIn, Indeed, Rozee, Bayt, Mustakbil, Glassdoor, Dice, official career pages / ATS)
  - Extra Google searches limited to Rozee / Mustakbil / Bayt / Indeed Pakistan
  - LinkedIn hiring POSTS (recruiter posts) in Pakistan
  - Company career pages via public Greenhouse / Lever / Ashby job feeds
  - WeWorkRemotely is OFF by default (set ENABLE_WWR=true to turn it on)
  - Stricter title filter and region filter for worldwide remote jobs

SerpAPI usage per run: 7 searches (free plan = 250 per month).
"""
import os, re, json, sys, html, smtplib, datetime, time, unicodedata
from urllib.parse import urlparse
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText

import requests
import feedparser

UA = {"User-Agent": "Mozilla/5.0 (personal job digest)"}
SEEN_FILE = "seen.json"
MAIL_TO = os.environ.get("MAIL_TO", "hamid.ciit.09@gmail.com")
MAIL_FROM = os.environ.get("MAIL_FROM", MAIL_TO)
DAYS = int(os.environ.get("DAYS", "3") or 3)              # Pakistan jobs
REMOTE_DAYS = int(os.environ.get("REMOTE_DAYS", "7") or 7)  # worldwide remote jobs
IGNORE_SEEN = os.environ.get("IGNORE_SEEN", "false").lower() == "true"
ENABLE_WWR = os.environ.get("ENABLE_WWR", "false").lower() == "true"
MIN_SCORE = 3
UTC = datetime.timezone.utc
NOW = datetime.datetime.now(UTC)

# ---- Resume keywords (weights) ----------------------------------------------
KW = {
    "devops": 3, "kubernetes": 3, "eks": 3, "terraform": 3, "aws": 3,
    "argocd": 3, "gitops": 3, "ansible": 2, "docker": 2, "ci/cd": 2,
    "jenkins": 2, "github actions": 2, "helm": 2, "prometheus": 2,
    "grafana": 2, "linux": 2, "sre": 2, "site reliability": 2,
    "platform engineer": 2, "infrastructure": 2, "cloud": 2,
    "python": 1, "bash": 1, "cloudwatch": 1, "elk": 1, "iac": 1,
}
TITLE_OK = re.compile(
    r"devops|\bsre\b|site reliability|cloud|platform engineer|infrastructure|"
    r"kubernetes|release engineer|production engineer", re.I)
TITLE_BAD = re.compile(
    r"intern\b|internship|director|head of|\bvp\b|principal|\bstaff\b|manager|"
    r"sales|marketing|recruit|support engineer|technical support|help ?desk|"
    r"data platform|data engineer|machine learning|\bml\b|\bai engineer|"
    r"client platform|endpoint|enterprise platform|windows|macos|chromeos|"
    r"mobile|atlassian|jira|software engineer|systems? administrator|it systems", re.I)

PK_TIER1 = ("islamabad", "rawalpindi", "lahore")
PK_OTHER = ("karachi", "peshawar", "multan", "bahawalpur")
POSITIVE_LOC = ("worldwide", "anywhere", "global", "pakistan", "asia", "apac",
                "south asia", "international", "any location")
NEG_REGION = re.compile(
    r"\b(emea|europe|eu|us|usa|u\.s\.|north america|latam|latin america|"
    r"canada|uk|united kingdom|brazil|mexico|costa rica)\b", re.I)
STRONG_NEG_DESC = re.compile(
    r"must (be located|reside|live) in|us citizens? only|authorized to work in the|"
    r"work authorization in the (us|united states|eu|uk)|"
    r"only (considering|accepting) (candidates|applicants) (from|in)", re.I)
HIRING_RE = re.compile(
    r"hiring|looking for|vacanc|opening|openings|join (our|us)|send (your )?(cv|resume)|"
    r"apply|dm me|email (your|me)", re.I)
SPAM_POST_RE = re.compile(
    r"save these|websites|interview|follow .* for more|tips|how to|free course|"
    r"cheat ?sheet|roadmap|europe|usa\b|us only|uk\b", re.I)
LISTING_RE = re.compile(r"^\s*[\d,\+]+\s+.*\bjobs?\b|\bjobs? in\b|jobs? (vacancies|openings)", re.I)
LISTING_URL_RE = re.compile(r"-jobs\.html|/jsearch/|/jobs-in-|/jobs/in-|/q-.*-l-", re.I)
NON_ROLE_POST_RE = re.compile(
    r"test manager|\bqa\b|tester|dynamics|\bsap\b|salesforce|data analyst|"
    r"business analyst|project manager|product manager", re.I)
AZURE_DEVOPS_TOOL_RE = re.compile(r"azure devops|\bado\b", re.I)
REAL_DEVOPS_RE = re.compile(
    r"devops engineer|\bsre\b|site reliability|kubernetes|terraform|cloud engineer|"
    r"platform engineer|infrastructure engineer", re.I)
ROLE_RE = re.compile(
    r"devops|\bsre\b|site reliability|cloud engineer|kubernetes|terraform|"
    r"infrastructure engineer|platform engineer|aws engineer", re.I)

# ---- Trusted sources --------------------------------------------------------
TRUSTED = (
    "linkedin.com", "indeed.com", "rozee.pk", "bayt.com", "mustakbil.com",
    "glassdoor.com", "dice.com", "greenhouse.io", "lever.co", "ashbyhq.com",
    "workable.com", "smartrecruiters.com", "bamboohr.com", "recruitee.com",
    "breezy.hr", "myworkdayjobs.com", "icims.com", "teamtailor.com",
)
BLOCKED = ("jobleads", "learn4good", "up2staff", "jooble", "jobrapido")
CAREER_RE = re.compile(r"(^|\.)careers?\.|/careers?(/|$|\?)", re.I)


def is_trusted(url):
    try:
        u = urlparse(url)
    except Exception:
        return False
    host, path = u.netloc.lower(), u.path.lower()
    if any(b in host for b in BLOCKED):
        return False
    if any(host == t or host.endswith("." + t) for t in TRUSTED):
        return True
    return bool(CAREER_RE.search(host + path))


def domain(url):
    h = urlparse(url).netloc.lower()
    return h[4:] if h.startswith("www.") else h


# ---- Company career pages (public ATS feeds). Edit freely. -------------------
# Unverified tokens are skipped silently if they fail. Only jobs whose location
# says Pakistan or worldwide/anywhere/Asia are kept.
COMPANIES = {
    "greenhouse": ["gitlab", "cloudflare", "datadog", "elastic", "mongodb", "twilio",
                   "okta", "dropbox", "reddit", "gusto", "databricks", "coinbase"],
    "lever": ["palantir", "spotify"],
    "ashby": ["notion", "ramp", "linear"],
}

# ---- Target companies (merged from your Google list, F6S list and mine) -------
# "Name|alias" entries: first name is shown, aliases also match.
# SEARCH list = established employers likely to hire DevOps; searched on LinkedIn jobs
# in batches when you tick "company_search". OTHER = small agencies/startups: only
# highlighted with a star if they show up in any result.
TARGETS_SEARCH = [
    "Emumba", "Systems Limited|Systems Ltd|SystemsLtd", "10Pearls", "Devsinc",
    "Folio3", "NetSol|NetSol Technologies", "Contour Software", "Teradata", "Ovex",
    "KalSoft", "Arbisoft", "Afiniti", "VentureDive", "Tkxel", "Techlogix", "i2c",
    "Ibex|TRG", "LMKR", "CyberSoft", "Jazz", "Telenor", "Zong", "PTCL", "Nayatel",
    "Huawei", "Ericsson", "Careem", "Daraz", "NayaPay", "Easypaisa", "JazzCash",
    "Bykea", "HBL", "Meezan Bank", "Bank Alfalah", "Discretelogix", "Bravado Solutions",
    "DPL", "IOTA Solutions", "Ropstam", "Centangle", "Growstep", "TopGrade|WhattNexus",
]
TARGETS_OTHER = [
    "Bit Technologies", "Jantrah Tech", "Software Development Hub", "Nuexus", "CDL",
    "Redis Solution", "SignUp Solution", "Coding Souls", "Viremp", "Quaid Technologies",
    "Eziline", "FoobarDigital", "CodesTechVista", "Neon Web", "Circular Byte",
    "ScholarIn", "Startup OS", "Testly|Vortech", "Acumano", "Artnex", "Arlo.fyi",
    "Silvanexum", "APRO", "Doerz.tech", "ZEVQYN", "Digital Premier Solutions",
    "JobConnects", "grothiv", "CyMax", "Tryonixs", "Codivox", "Combinator.Network",
    "M TECHUB", "MECHA Innovations", "SA Solutions", "Dream_X", "somiqo",
    "Digital Silk Route", "HosterPK", "Shopsy.pk", "NovelsHub", "ibraidaofficial",
    "Brandoryx", "IT Guy", "Graphiters", "Tech Munk", "Fantisco", "Digital Tajir",
    "UP cure-way",
]
COMPANY_SEARCH = os.environ.get("COMPANY_SEARCH", "false").lower() == "true"


def _target_patterns():
    pats = []
    for entry in TARGETS_SEARCH + TARGETS_OTHER:
        names = entry.split("|")
        for n in names:
            pats.append((names[0], re.compile(
                r"(?<![a-z0-9])" + re.escape(n.lower()) + r"(?![a-z0-9])")))
    return pats


TARGET_PATTERNS = _target_patterns()


def target_of(j):
    text = f"{j['company']} {j['title']}"
    if j["kind"] == "post":
        text += f" {j['snippet']}"
    text = text.lower()
    for name, pat in TARGET_PATTERNS:
        if pat.search(text):
            return name
    return ""


# ---- SerpAPI queries (7 per run) --------------------------------------------
GJOBS_QUERIES = [
    ("DevOps Engineer", "Islamabad, Pakistan"),
    ("DevOps Engineer", "Lahore, Pakistan"),
    ("DevOps Engineer remote", "Pakistan"),
]
ROLES = '(devops OR sre OR "cloud engineer")'
WEB_QUERIES = [
    ("(site:rozee.pk OR site:mustakbil.com OR site:bayt.com) devops engineer", "web"),
    ("site:pk.indeed.com devops engineer", "web"),
    (f"site:linkedin.com/posts hiring {ROLES} (Islamabad OR Lahore OR Rawalpindi)", "post"),
    (f"site:linkedin.com/posts hiring {ROLES} Pakistan", "post"),
]
PK_ONLY_DOMAINS = ("rozee.pk", "mustakbil.com", "pk.indeed.com")


# ---- Helpers ----------------------------------------------------------------
def unaccent(s):
    """'Karāchi' -> 'Karachi' so city names match."""
    return "".join(c for c in unicodedata.normalize("NFKD", s or "") if not unicodedata.combining(c))


def company_from_title(title):
    """LinkedIn job titles look like 'DevOps Engineer at ACME — Lahore' or 'ACME hiring ...'."""
    t = re.sub(r"\s*\|\s*LinkedIn\s*$", "", (title or "").strip(), flags=re.I)
    m = re.match(r"^(.+?)\s+hiring\s+.+", t, re.I)
    if m:
        return m.group(1).strip()
    if " at " in t:
        c = re.split(r"\s+[\u2014\u2013|]\s+|\s+-\s+", t.rsplit(" at ", 1)[1])[0]
        return c.strip(" .\u2026")
    return ""


def strip_html(s):
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s or "")).strip()


def age_from_dt(v):
    """Datetime / epoch / ISO string -> age in days (float) or None."""
    if v in (None, ""):
        return None
    try:
        if isinstance(v, time.struct_time):
            d = datetime.datetime(*v[:6], tzinfo=UTC)
        elif isinstance(v, (int, float)):
            d = datetime.datetime.fromtimestamp(v / 1000 if v > 1e11 else v, tz=UTC)
        else:
            d = datetime.datetime.fromisoformat(str(v).strip().replace("Z", "+00:00").replace(" ", "T"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=UTC)
        return max((NOW - d).total_seconds() / 86400, 0)
    except Exception:
        return None


def age_from_ago(s):
    """'3 days ago' / '5 hours ago' -> days (float) or None."""
    s = (s or "").lower()
    if not s:
        return None
    if "just now" in s or "today" in s:
        return 0.0
    m = re.search(r"(\d+)\+?\s*(minute|hour|day|week|month)", s)
    if not m:
        return None
    n, unit = int(m.group(1)), m.group(2)
    return n * {"minute": 1 / 1440, "hour": 1 / 24, "day": 1, "week": 7, "month": 30}[unit]


def age_from_linkedin_url(url):
    """LinkedIn post IDs embed the post time: (id >> 22) = milliseconds since epoch."""
    m = re.search(r"(?:activity|ugcPost|share)[-:](\d{16,20})", url or "")
    if not m:
        return None
    try:
        ms = int(m.group(1)) >> 22
        return max((NOW.timestamp() - ms / 1000) / 86400, 0)
    except Exception:
        return None


def job(title, company, location, url, source, desc="", remote=None,
        kind="feed", age=None, snippet=""):
    return dict(title=strip_html(title), company=strip_html(company),
                location=strip_html(location), url=url or "", source=source,
                desc=strip_html(desc), remote=remote, kind=kind, age=age,
                snippet=strip_html(snippet))


def fresh(j, days=None):
    days = DAYS if days is None else days
    if j["kind"] == "post" and j["age"] is None:
        return False
    return j["age"] is None or j["age"] <= days + 0.5


SERP_CALLS = []
ERRORS = []
NOTES = []


def serp(params):
    key = os.environ.get("SERPAPI_KEY")
    if not key:
        ERRORS.append("SERPAPI_KEY secret is missing")
        return {}
    p = {"gl": "pk", "hl": "en", "api_key": key}
    p.update(params)  # a search can override the country (web searches use "us")
    d = requests.get("https://serpapi.com/search.json", params=p, timeout=60).json()
    SERP_CALLS.append(f"{params.get('engine')}: {str(params.get('q'))[:50]}")
    if "error" in d:
        print("SerpAPI:", d["error"], file=sys.stderr)
        ERRORS.append(f"SerpAPI ({params.get('engine')}): {d['error']}")
    return d


# ---- Sources ----------------------------------------------------------------
def fetch_gjobs():
    chips = ("date_posted:today" if DAYS <= 1 else
             "date_posted:3days" if DAYS <= 3 else "date_posted:week")
    out, skipped = [], []
    for q, loc in GJOBS_QUERIES:
        d = serp({"engine": "google_jobs", "q": q, "location": loc, "chips": chips})
        for j in d.get("jobs_results", []):
            link = next((o["link"] for o in (j.get("apply_options") or [])
                         if o.get("link") and is_trusted(o["link"])), None)
            if not link:
                for o in (j.get("apply_options") or [])[:1]:
                    skipped.append(domain(o.get("link", "")) or "unknown")
                continue  # no trusted apply link -> skip
            ext = j.get("detected_extensions", {})
            out.append(job(j.get("title"), j.get("company_name"), j.get("location"),
                           link, "Google Jobs / " + domain(link), j.get("description"),
                           bool(ext.get("work_from_home")), "board",
                           age_from_ago(ext.get("posted_at", ""))))
    if skipped:
        top = ", ".join(f"{d} x{skipped.count(d)}" for d in sorted(set(skipped),
                        key=lambda x: -skipped.count(x))[:6])
        NOTES.append(f"Google Jobs: {len(skipped)} results skipped, no trusted apply link ({top})")
    return out


def _google(q, retry=True):
    """Google web search via SerpAPI. Returns (results, restricted_by_date)."""
    tbs = "qdr:d" if DAYS <= 1 else "qdr:w"
    # Google returns nothing for these site: searches when the country is Pakistan,
    # so web searches use gl=us (the sites themselves are Pakistan-focused anyway).
    d = serp({"engine": "google", "q": q, "num": 20, "tbs": tbs, "gl": "us"})
    results, restricted = d.get("organic_results", []), True
    if not results and not retry:
        if ERRORS and ERRORS[-1].startswith("SerpAPI (google)"):
            ERRORS.pop()  # an empty batch is normal, not an error
        return [], True
    if not results:
        if ERRORS and ERRORS[-1].startswith("SerpAPI (google)"):
            ERRORS.pop()
        NOTES.append(f"No results with date limit, retried without: {q[:60]}")
        d = serp({"engine": "google", "q": q, "num": 20, "gl": "us"})
        results, restricted = d.get("organic_results", []), False
    return results, restricted


def fetch_web():
    out = []
    for q, kind in WEB_QUERIES:
        results, restricted = _google(q)
        for r in results:
            link = r.get("link", "")
            if not link:
                continue
            if kind == "web" and not is_trusted(link):
                continue
            age = age_from_ago(r.get("date", ""))
            if kind == "post":
                age = age_from_linkedin_url(link)  # exact date from the post ID
            if not restricted and age is None:
                continue  # cannot verify freshness
            src = "LinkedIn post" if kind == "post" else domain(link)
            loc = "Pakistan" if kind == "web" and any(
                domain(link).endswith(x) for x in PK_ONLY_DOMAINS) else ""
            comp = company_from_title(r.get("title", "")) if "linkedin.com/jobs" in link else ""
            out.append(job(r.get("title"), comp, loc, link, src, "", None, kind,
                           age, r.get("snippet", "")))
    return out


def fetch_companies():
    """LinkedIn job pages for the target companies, searched in batches of 8 names."""
    if not COMPANY_SEARCH:
        return []
    names = [e.split("|")[0] for e in TARGETS_SEARCH]
    out = []
    for i in range(0, len(names), 8):
        batch = " OR ".join(f'"{n}"' for n in names[i:i + 8])
        q = f'site:pk.linkedin.com/jobs/view (devops OR sre OR "cloud engineer") ({batch})'
        results, restricted = _google(q, retry=False)
        for r in results:
            link = r.get("link", "")
            if not link or not is_trusted(link):
                continue
            age = age_from_ago(r.get("date", ""))
            if not restricted and age is None:
                continue
            out.append(job(r.get("title"), company_from_title(r.get("title", "")),
                           "Pakistan", link, "LinkedIn (target company)", "", None,
                           "web", age, r.get("snippet", "")))
    return out


def fetch_remotive():
    r = requests.get("https://remotive.com/api/remote-jobs",
                     params={"category": "devops", "limit": 100}, headers=UA, timeout=60)
    return [job(j["title"], j["company_name"], j.get("candidate_required_location"),
                j["url"], "Remotive", j.get("description"), True, "feed",
                age_from_dt(j.get("publication_date")))
            for j in r.json().get("jobs", [])]


def fetch_remoteok():
    r = requests.get("https://remoteok.com/api", params={"tag": "devops"},
                     headers=UA, timeout=60)
    return [job(j.get("position"), j.get("company"), j.get("location"), j.get("url"),
                "RemoteOK", j.get("description"), True, "feed",
                age_from_dt(j.get("epoch") or j.get("date")))
            for j in r.json()[1:] if isinstance(j, dict)]


def fetch_jobicy():
    r = requests.get("https://jobicy.com/api/v2/remote-jobs",
                     params={"count": 100, "tag": "devops"}, headers=UA, timeout=60)
    return [job(j.get("jobTitle"), j.get("companyName"), j.get("jobGeo"), j.get("url"),
                "Jobicy", j.get("jobDescription"), True, "feed",
                age_from_dt(j.get("pubDate")))
            for j in r.json().get("jobs", [])]


def fetch_wwr():
    if not ENABLE_WWR:
        return []
    d = feedparser.parse("https://weworkremotely.com/categories/remote-devops-sysadmin-jobs.rss")
    out = []
    for e in d.entries:
        company, _, title = e.get("title", "").partition(": ")
        out.append(job(title or company, company if title else "", e.get("region", ""),
                       e.get("link"), "WeWorkRemotely", e.get("summary"), True, "feed",
                       age_from_dt(e.get("published_parsed"))))
    return out


def fetch_ats():
    out = []
    for token in COMPANIES.get("greenhouse", []):
        try:
            r = requests.get(f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs",
                             headers=UA, timeout=40)
            for j in r.json().get("jobs", []):
                if not TITLE_OK.search(j.get("title", "")):
                    continue
                out.append(job(j["title"], token, (j.get("location") or {}).get("name", ""),
                               j["absolute_url"], f"Career page: {token}", "", None, "ats",
                               age_from_dt(j.get("updated_at"))))
        except Exception as e:
            print(f"greenhouse/{token} skipped: {e}", file=sys.stderr)
    for token in COMPANIES.get("lever", []):
        try:
            r = requests.get(f"https://api.lever.co/v0/postings/{token}?mode=json",
                             headers=UA, timeout=40)
            for j in r.json():
                if not TITLE_OK.search(j.get("text", "")):
                    continue
                out.append(job(j["text"], token, (j.get("categories") or {}).get("location", ""),
                               j["hostedUrl"], f"Career page: {token}",
                               j.get("descriptionPlain", ""), None, "ats",
                               age_from_dt(j.get("createdAt"))))
        except Exception as e:
            print(f"lever/{token} skipped: {e}", file=sys.stderr)
    for token in COMPANIES.get("ashby", []):
        try:
            r = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{token}",
                             headers=UA, timeout=40)
            for j in r.json().get("jobs", []):
                if not TITLE_OK.search(j.get("title", "")):
                    continue
                out.append(job(j["title"], token, j.get("location", ""), j.get("jobUrl"),
                               f"Career page: {token}", j.get("descriptionPlain", ""),
                               j.get("isRemote"), "ats", age_from_dt(j.get("publishedAt"))))
        except Exception as e:
            print(f"ashby/{token} skipped: {e}", file=sys.stderr)
    return out


# ---- Classification ---------------------------------------------------------
def classify(j):
    """Return (tier, label) or None. Tier 5 = LinkedIn post."""
    kind = j["kind"]
    loc = unaccent(j["location"]).lower()
    title = unaccent(j["title"]).lower()
    text = f"{title} {loc} {unaccent(j['snippet']).lower()}"
    is_remote = bool(j["remote"]) or any(w in text for w in ("remote", "work from home", "wfh"))

    if kind == "post":
        if not (HIRING_RE.search(text) and ROLE_RE.search(text)):
            return None
        if SPAM_POST_RE.search(text) or NON_ROLE_POST_RE.search(text):
            return None
        if AZURE_DEVOPS_TOOL_RE.search(text) and not REAL_DEVOPS_RE.search(text):
            return None
        # must clearly mention Pakistan or a Pakistani city (not just "remote")
        if not any(c in text for c in PK_TIER1 + PK_OTHER + ("pakistan",)):
            return None
        return 5, "LinkedIn post"

    if kind == "web" and (LISTING_RE.search(j["title"]) or LISTING_URL_RE.search(j["url"])):
        return None  # search-result / listing pages, not a single job

    if kind in ("board", "web"):
        for c in PK_TIER1:
            if c in text:
                return 1, "Pakistan: " + c.title()
        if any(c in text for c in PK_OTHER) or "pakistan" in text:
            if is_remote:
                return 2, "Pakistan remote"
            if "pakistan" in text and not any(c in text for c in PK_OTHER):
                return 2, "Pakistan (verify city / remote)"
            return None
        if kind == "board" and is_remote and loc in ("", "anywhere"):
            return 4, "Remote (verify eligibility)"
        return None

    # kind == feed / ats: worldwide remote or Pakistan offices
    for c in PK_TIER1:
        if c in loc:
            return 1, "Pakistan: " + c.title()
    if "pakistan" in loc or any(c in loc for c in PK_OTHER):
        return 2, "Pakistan: " + j["location"]
    if NEG_REGION.search(title) and not re.search(r"asia|apac|pakistan", title, re.I):
        return None
    if STRONG_NEG_DESC.search(j["desc"]):
        return None
    if any(p in loc for p in POSITIVE_LOC):
        return 3, "Remote: " + j["location"]
    if kind == "feed" and loc in ("", "remote", "remote work"):
        return 4, "Remote (verify eligibility)"
    return None


def score_job(j):
    text = f'{j["title"]} {j["desc"]} {j["snippet"]}'.lower()
    s = sum(w for k, w in KW.items() if re.search(r"\b" + re.escape(k) + r"\b", text))
    if re.search(r"devops|sre|site reliability|cloud", j["title"], re.I):
        s += 3
    return s


def key_of(url):
    return url.split("?")[0].split("#")[0]


def posted_label(age):
    if age is None:
        return "-"
    return "today" if age < 1 else f"{int(round(age))}d ago"


# ---- Email ------------------------------------------------------------------
def build_diag(counts, stats):
    cols = ["fetched", "seen/dup", "too old", "title", "location/eligibility",
            "low match", "kept"]
    h = ["<hr><h4>Diagnostics (what each source returned)</h4>",
         "<p style='font-size:12px'>Fetch functions: " +
         ", ".join(f"{k}={v}" for k, v in counts.items()) +
         f". SerpAPI searches used: {len(SERP_CALLS)}.</p>"]
    if ERRORS:
        h.append("<p style='font-size:12px;color:#b00'>Errors: " +
                 html.escape("; ".join(ERRORS)) + "</p>")
    if NOTES:
        h.append("<p style='font-size:12px'>Notes: " + html.escape("; ".join(NOTES)) + "</p>")
    h.append("<table border='1' cellpadding='4' cellspacing='0' "
             "style='border-collapse:collapse;font-family:Arial;font-size:12px'>"
             "<tr><th>Source</th>" + "".join(f"<th>{c}</th>" for c in cols) + "</tr>")
    for g, st in sorted(stats.items()):
        h.append(f"<tr><td>{html.escape(g)}</td>" +
                 "".join(f"<td>{st.get(c, 0)}</td>" for c in cols) + "</tr>")
    h.append("</table>")
    return "".join(h)


def build_email(rows, diag=""):
    today = datetime.date.today().isoformat()

    def window(n):
        return "last 24 hours" if n <= 1 else f"last {n} days"

    th = ("<table border='1' cellpadding='6' cellspacing='0' "
          "style='border-collapse:collapse;font-family:Arial;font-size:13px'>")
    head = ("<tr><th>Title</th><th>Company</th><th>Location</th><th>Source</th>"
            "<th>Posted</th><th>Match</th><th>Apply</th></tr>")

    def table(group):
        out = [th + head]
        for r in group:
            out.append(
                f"<tr><td>{html.escape(r['title'])}</td>"
                f"<td>{'&#9733; ' if r['target'] else ''}{html.escape(r['company'] or r['target'])}</td>"
                f"<td>{html.escape(r['label'])}</td><td>{html.escape(r['source'])}</td>"
                f"<td>{posted_label(r['age'])}</td><td>{r['score']}</td>"
                f"<td><a href='{html.escape(r['url'])}'>Open</a></td></tr>")
        out.append("</table>")
        return "".join(out)

    pk = [r for r in rows if r["tier"] in (1, 2, 5)]
    remote = [r for r in rows if r["tier"] in (3, 4)]
    parts = [f"<h2>DevOps jobs - {today}</h2>",
             f"<h2 style='background:#e8f0fe;padding:6px'>PART 1: Pakistan jobs "
             f"({window(DAYS)})</h2>"]
    if not pk:
        parts.append("<p>No new Pakistan jobs in this window.</p>")
    for t, name in ((1, "Islamabad / Rawalpindi / Lahore"),
                    (2, "Pakistan remote, or city not shown (verify city / remote)")):
        g = [r for r in pk if r["tier"] == t]
        if g:
            parts.append(f"<h3>{name} ({len(g)})</h3>" + table(g))
    posts = [r for r in pk if r["tier"] == 5]
    if posts:
        parts.append(f"<h3>LinkedIn recruiter posts ({len(posts)})</h3>{th}"
                     "<tr><th>Post</th><th>Preview</th><th>Posted</th><th>Link</th></tr>")
        for r in posts:
            parts.append(
                f"<tr><td>{html.escape(r['title'])}</td>"
                f"<td>{html.escape(r['snippet'][:220])}</td>"
                f"<td>{posted_label(r['age'])}</td>"
                f"<td><a href='{html.escape(r['url'])}'>Open</a></td></tr>")
        parts.append("</table>")

    parts.append(f"<h2 style='background:#e6f4ea;padding:6px'>PART 2: Worldwide remote jobs "
                 f"({window(REMOTE_DAYS)})</h2>")
    if not remote:
        parts.append("<p>No new worldwide remote jobs open to Pakistan in this window.</p>")
    for t, name in ((3, "Worldwide / anywhere / Asia / Pakistan allowed"),
                    (4, "Remote, eligibility unclear (verify before applying)")):
        g = [r for r in remote if r["tier"] == t]
        if g:
            parts.append(f"<h3>{name} ({len(g)})</h3>" + table(g))

    parts.append("<p style='color:#666;font-size:12px'>Match = how many of your resume "
                 "keywords appear (higher is closer). Always confirm on the official "
                 "posting and read the location rule before applying.</p>")
    parts.append(diag)
    subject = (f"Job digest {today}: {len(pk)} Pakistan + {len(remote)} remote "
               f"new matches")
    return subject, "".join(parts)


def send_mail(subject, body_html):
    pwd = os.environ.get("GMAIL_APP_PASSWORD")
    if not pwd:
        print("GMAIL_APP_PASSWORD not set; not sending.\n", subject)
        return
    msg = MIMEMultipart("alternative")
    msg["Subject"], msg["From"], msg["To"] = subject, MAIL_FROM, MAIL_TO
    msg.attach(MIMEText(body_html, "html"))
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as s:
        s.login(MAIL_FROM, pwd)
        s.sendmail(MAIL_FROM, [MAIL_TO], msg.as_string())


# ---- Main -------------------------------------------------------------------
def main():
    try:
        seen = json.load(open(SEEN_FILE))
    except Exception:
        seen = []
    seen_set = set() if IGNORE_SEEN else set(seen)

    jobs, counts = [], {}
    for f in (fetch_gjobs, fetch_web, fetch_companies, fetch_ats, fetch_remotive, fetch_remoteok,
              fetch_jobicy, fetch_wwr):
        try:
            got = f()
            counts[f.__name__] = len(got)
            print(f"{f.__name__}: {len(got)} fetched")
            jobs += got
        except Exception as e:
            counts[f.__name__] = "FAILED"
            ERRORS.append(f"{f.__name__}: {e}")
            print(f"{f.__name__} failed: {e}", file=sys.stderr)

    rows, batch = [], set()
    stats = {}

    def grp(j):
        src = j["source"]
        if src.startswith("Career page"):
            return "Career pages"
        if src.startswith("Google Jobs"):
            return "Google Jobs"
        return src

    for j in jobs:
        st = stats.setdefault(grp(j), {})

        def drop(reason):
            st[reason] = st.get(reason, 0) + 1

        st["fetched"] = st.get("fetched", 0) + 1
        k = key_of(j["url"])
        if not k or k in seen_set or k in batch:
            drop("seen/dup")
            continue
        if j["kind"] != "post":
            if not TITLE_OK.search(j["title"]) or TITLE_BAD.search(j["title"]):
                drop("title")
                continue
        c = classify(j)
        if not c:
            drop("location/eligibility")
            continue
        window = REMOTE_DAYS if c[0] in (3, 4) else DAYS
        if not fresh(j, window):
            drop("too old")
            continue
        sc = score_job(j)
        if j["kind"] != "post" and sc < MIN_SCORE:
            drop("low match")
            continue
        batch.add(k)
        st["kept"] = st.get("kept", 0) + 1
        tgt = target_of(j)
        rows.append(dict(j, tier=c[0], label=c[1], score=sc, target=tgt))

    rows.sort(key=lambda r: (r["tier"], not r["target"], -r["score"],
                             r["age"] if r["age"] is not None else 99))
    print("per source:", json.dumps(stats))
    subject, body = build_email(rows, build_diag(counts, stats))
    send_mail(subject, body)

    seen = (seen + [key_of(r["url"]) for r in rows])[-5000:]
    json.dump(seen, open(SEEN_FILE, "w"), indent=0)
    print(f"Sent {len(rows)} jobs (Pakistan window: {DAYS}d, remote window: {REMOTE_DAYS}d)")


if __name__ == "__main__":
    main()
