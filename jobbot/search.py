"""Quick search: a CV and a short form in one folder -> a ranked list of open jobs, with no profile to write.

    jobbot search [--folder my-search]

1. Reads the newest CV in the folder (PDF, DOCX, TXT or MD) and `preferences.yaml` (every answer optional).
2. Works out the search: roles, where the person lives, work modes, regions they can be hired from, languages,
   years of experience. Form answers win; the rest comes from the CV (jobbot/cvread.py).
3. Funnel over the open ATS index (~1M postings, title and location only): a cheap word filter on every title, then
   local embeddings on the few thousand that pass, then the full posting from the ATS API for the best ones.
   Remote job boards are searched with the same roles when remote work is wanted.
4. Drops what the person can't take (location, language, eligibility, seniority, salary floor), ranks the rest by
   how well each posting matches the CV text, and writes results.html and results.csv into the folder.

Nothing is written to the tracker database and no API key is used. The embedding cache is shared with `discover`.
"""

from __future__ import annotations

import concurrent.futures as cf
import csv
import html
import json
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

import requests
import yaml

from . import cvread
from .places import (
    COUNTRIES,
    LANGUAGES,
    REGION_GROUPS,
    WORD_COVERS,
    country_named,
    find_places,
    fold,
    language_named,
    languages_of,
    region_key,
    region_of,
    text_language,
)

PREFS_FILE = "preferences.yaml"
READABLE = {"Greenhouse", "Lever", "Ashby"}  # ATSs with a public API for the full posting
MIN_TITLE_FIT = 0.55     # embedding similarity of a title to the closest role, when the title shares the role's words
CLOSE_TITLE_FIT = 0.7    # ...and when it doesn't (board results: "Applied Scientist" for "Data Scientist")
SHOW = 150               # rows shown in results.html (results.csv has all)
MAX_EMBED_TITLES = 6000


class SearchError(Exception):
    """A problem the user can fix; the message says how."""


# ------------------------------------------------------------------ the form

MODES = {"remote": "remote", "remoto": "remote", "remota": "remote", "wfh": "remote", "home": "remote",
         "hybrid": "hybrid", "hibrido": "hybrid", "hibrida": "hybrid",
         "onsite": "onsite", "on-site": "onsite", "on site": "onsite", "office": "onsite", "oficina": "onsite",
         "presencial": "onsite", "in-office": "onsite", "in office": "onsite"}
ALL_MODES = {"any", "all", "cualquiera", "todas", "todos", "todo", "any of them"}


@dataclass
class Prefs:
    location: str | None = None
    work_mode: list[str] = field(default_factory=list)
    regions: list[str] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    languages: list[str] = field(default_factory=list)
    min_salary: float | None = None
    warnings: list[str] = field(default_factory=list)


def _items(value, key: str, warnings: list[str]) -> list[str]:
    if value is None or value == "":
        return []
    if isinstance(value, bool):  # YAML reads a bare `no`/`yes` as a boolean
        warnings.append(f"{key}: could not read {value!r}; put the answer in quotes")
        return []
    if isinstance(value, (int, float)):
        return [str(value)]
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p.strip() for p in re.split(r",|;|\bor\b|\by\b|\band\b|/", str(value)) if p.strip()]


def _salary(value, warnings: list[str]) -> float | None:
    if value in (None, ""):
        return None
    m = re.search(r"(\d[\d.,]*)\s*(k)?", str(value).lower())
    if not m:
        warnings.append(f"min_salary_usd_year: could not read {value!r}")
        return None
    digits = re.sub(r"[.,](?=\d{3}\b)", "", m.group(1)).replace(",", ".")
    try:
        amount = float(digits) * (1000 if m.group(2) else 1)
    except ValueError:
        warnings.append(f"min_salary_usd_year: could not read {value!r}")
        return None
    if amount < 15000:
        warnings.append(f"min_salary_usd_year: {amount:,.0f} read as a monthly salary ({amount * 12:,.0f} a year)")
        amount *= 12
    return amount


def load_prefs(path: Path) -> Prefs:
    p = Prefs()
    if not path.exists():
        return p
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        p.warnings.append(f"{path.name} could not be read ({str(e).splitlines()[0]}); searching without it")
        return p
    if not isinstance(data, dict):
        p.warnings.append(f"{path.name} is not in the expected format; searching without it")
        return p
    loc = data.get("location")
    p.location = str(loc).strip() if loc not in (None, "") and not isinstance(loc, bool) else None
    for raw in _items(data.get("work_mode"), "work_mode", p.warnings):
        f = fold(raw)
        if f in ALL_MODES:
            p.work_mode += ["remote", "hybrid", "onsite"]
        elif f in MODES:
            p.work_mode.append(MODES[f])
        else:
            p.warnings.append(f"work_mode: '{raw}' is not remote, hybrid or onsite; ignored")
    p.work_mode = sorted(set(p.work_mode))
    p.regions = _items(data.get("regions"), "regions", p.warnings)
    p.roles = _items(data.get("roles"), "roles", p.warnings) if not isinstance(data.get("roles"), str) else [
        r.strip() for r in re.split(r",|;", data["roles"]) if r.strip()]
    p.languages = _items(data.get("languages"), "languages", p.warnings)
    p.min_salary = _salary(data.get("min_salary_usd_year"), p.warnings)
    return p


# ------------------------------------------------------------------ the plan

@dataclass
class Plan:
    roles: list[str]
    roles_from: str
    country: str | None
    city: str | None
    location_from: str
    modes: set[str]
    region_keys: set[str]          # regions a remote job may be restricted to
    countries: set[str]            # countries a remote job may be restricted to
    languages: set[str]
    years: int | None
    min_salary: float | None
    skills: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)
    named_countries: set[str] = field(default_factory=set)  # home + countries named in `regions:` (for display)

    @property
    def match_roles(self) -> list[str]:
        """Roles without seniority words, for comparing titles ('Junior Web Developer' -> 'Web Developer')."""
        return list(dict.fromkeys(_clean_role(r) or r for r in self.roles))

    def summary(self) -> list[tuple[str, str]]:
        where = ", ".join(x for x in (self.city, self.country) if x) or "unknown"
        regions = sorted(self.region_keys - {"worldwide"}) + sorted(self.named_countries)
        return [
            ("Roles", f"{', '.join(self.roles) or '-'} ({self.roles_from})"),
            ("Where you live", f"{where} ({self.location_from})"),
            ("Work mode", ", ".join(sorted(self.modes))),
            ("Remote jobs open to", "worldwide" + (", " + ", ".join(regions) if regions else "")),
            ("Languages", ", ".join(sorted(self.languages))),
            ("Experience", f"{self.years} years (from your CV)" if self.years is not None else "unknown"),
            ("Minimum salary", f"USD {self.min_salary:,.0f} a year" if self.min_salary else "no filter"),
        ]


ROLE_CATALOG = [
    "Software Engineer", "Backend Developer", "Frontend Developer", "Full Stack Developer", "Mobile Developer",
    "DevOps Engineer", "Site Reliability Engineer", "Cloud Engineer", "Data Engineer", "Data Scientist",
    "Data Analyst", "Machine Learning Engineer", "AI Engineer", "QA Engineer", "Security Engineer",
    "Solutions Architect", "Product Manager", "Project Manager", "Product Designer", "UX Designer",
    "Graphic Designer", "Technical Writer", "Business Analyst", "Financial Analyst", "Accountant",
    "Marketing Manager", "Digital Marketing Specialist", "Content Writer", "Sales Representative",
    "Account Executive", "Customer Success Manager", "Customer Support Specialist", "Recruiter",
    "HR Generalist", "Operations Manager", "Supply Chain Analyst", "Administrative Assistant", "Office Manager",
    "Teacher", "Nurse", "Lawyer", "Paralegal", "Electrical Engineer", "Mechanical Engineer", "Civil Engineer",
    "Research Scientist", "Translator", "Consultant",
]
SKILL_WORDS = ("python java javascript typescript react angular vue node golang ruby rails php laravel django flask "
               "fastapi .net c# c++ rust scala kotlin swift ios android flutter salesforce sap oracle sql aws azure gcp "
               "kubernetes terraform tableau looker figma shopify wordpress unity spark databricks snowflake dbt "
               "pytorch tensorflow excel quickbooks hubspot marketo zendesk jira").split()


def _clean_role(role: str) -> str:
    words = [w for w in re.split(r"\s+", re.sub(r"[&,()]", " ", role)) if w and fold(w) not in cvread.STOP]
    return " ".join(words)


def roles_from_catalog(text: str) -> list[str]:
    from .semantic import embed
    head = " ".join(text.split()[:250])
    sims = embed(ROLE_CATALOG) @ embed([head])[0]
    order = sims.argsort()[::-1][:3]
    return [ROLE_CATALOG[int(i)] for i in order]


def build_plan(cv: cvread.CVFacts, prefs: Prefs) -> Plan:
    notes = list(prefs.warnings)
    if prefs.roles:
        roles, roles_from = prefs.roles, "from preferences.yaml"
    elif cv.roles:
        roles, roles_from = cv.roles, "guessed from your CV; write `roles:` to change them"
    else:
        roles, roles_from = roles_from_catalog(cv.text), "closest common titles to your CV; write `roles:` to set yours"

    country, city, location_from = cv.country, cv.city, "from your CV"
    if prefs.location:
        named = country_named(prefs.location)
        head = prefs.location.split(",")[0].strip()
        if named:
            country, location_from = named, "from preferences.yaml"
            names = {fold(named)} | {fold(a) for a in COUNTRIES[named][1]}
            city = None if fold(head) in names or find_places(head)[0] - {named} else head
        else:
            city, country, location_from = head, None, "from preferences.yaml"
            notes.append(f"location: '{prefs.location}' has no country I recognize; write it as 'City, Country'")
    if not country and not city:
        location_from = "not found; write `location:` to search near you"

    modes = set(prefs.work_mode) or {"remote"}
    if modes - {"remote"} and not (country or city):
        notes.append("hybrid/on-site jobs need your location (`location:`); searching remote jobs only")
        modes = {"remote"}

    region_keys = {"worldwide"}
    countries: set[str] = {country} if country else set()
    named_countries = set(countries)
    if prefs.regions:
        for raw in prefs.regions:
            key = region_key(raw)
            named = None if key else country_named(raw)
            if key:
                region_keys |= REGION_GROUPS[key]
                countries |= {c for c, (r, _, _) in COUNTRIES.items() if r in REGION_GROUPS[key]}
            elif named:
                countries.add(named)
                named_countries.add(named)
            else:
                notes.append(f"regions: '{raw}' is not a region or country I know; ignored")
    elif region_of(country):
        region_keys.add(region_of(country))

    languages = {"english"} | cv.languages | languages_of(country)
    for raw in prefs.languages:
        lang = language_named(raw)
        if lang:
            languages.add(lang)
        else:
            notes.append(f"languages: '{raw}' is not a language I know; ignored")

    text = fold(cv.text)
    skills = {s for s in SKILL_WORDS if re.search(rf"(?<![a-z0-9]){re.escape(s)}(?![a-z0-9])", text)}
    return Plan(roles=roles, roles_from=roles_from, country=country, city=city, location_from=location_from,
                modes=modes, region_keys=region_keys, countries=countries, languages=languages, years=cv.years,
                min_salary=prefs.min_salary, skills=skills, notes=notes, named_countries=named_countries)


# ------------------------------------------------------------------ titles and seniority

def _accent_free(word: str) -> str:
    classes = {"a": "[aáàâä]", "e": "[eéèêë]", "i": "[iíìîï]", "o": "[oóòôö]", "u": "[uúùûü]", "n": "[nñ]"}
    return "".join(classes.get(c, re.escape(c)) for c in word)


class Matcher:
    """Cheap word filter for job titles: shares a job word with one of the roles ('engineer' ~ 'developer') and,
    when the role has other words, at least one of them. 0 = no match, 0.5 = job word only, >= 1 = specific."""

    def __init__(self, roles: list[str], skills: set[str] | None = None):
        self.roles = []
        for r in roles:
            toks = cvread.tokens(r)
            heads = cvread.head_groups(toks)
            mods = {t for t in toks if t not in cvread.STOP and t not in cvread.HEAD_OF}
            self.roles.append((heads, mods))
        self.skills = set(skills or ())
        # Fast first look on the raw title: does it contain any job word of these roles (accents optional)?
        words = sorted({w for heads, _ in self.roles for g in heads for w in cvread.HEADS[g].split()}, key=len)
        self.quick = None if not words or any(not heads for heads, _ in self.roles) else re.compile(
            "|".join(_accent_free(w) for w in words), re.I)

    def score(self, title: str) -> float:
        if self.quick is not None and not self.quick.search(title):
            return 0.0
        toks = cvread.tokens(title)
        tset, heads = set(toks), cvread.head_groups(toks)
        best = 0.0
        for rheads, rmods in self.roles:
            if not rheads:
                m = len(rmods & tset)
                if rmods and m >= max(1, (len(rmods) + 1) // 2):
                    best = max(best, 1 + m / len(rmods))
                continue
            if not rheads & heads:
                continue
            m = len(rmods & tset)
            if m:
                best = max(best, 1 + m / len(rmods))
            elif not rmods:
                best = max(best, 1.0)
            elif tset & self.skills:
                best = max(best, 0.9)
            else:
                best = max(best, 0.5)
        return best


INTERN = re.compile(r"\b(intern|internship|trainee|apprentice|becari[oa]|pasant[ei]|practicante|werkstudent\w*|"
                    r"praktikum|praktikant\w*|stagiaire|new grad|graduate program|working student|student (?:assistant|"
                    r"worker|job)|ausbildung\w*)\b")
JUNIOR = re.compile(r"\b(junior|jr|entry[- ]level|associate engineer|trainee)\b")
SENIOR = re.compile(r"\b(senior|sr|staff|principal|lead|head|director|architect|manager)\b")
EXEC = re.compile(r"\b(director|vp|vice president|head of|chief|cto|ceo|cfo|coo|svp|evp)\b")


def seniority_ok(title: str, level: str | None, years: int | None) -> str | None:
    """None when the level fits, else why not."""
    if years is None:
        return None
    t = fold(title)
    if years >= 2 and (level == "intern" or INTERN.search(t)):
        return "internship / student role"
    if years >= 4 and (level == "entry" or JUNIOR.search(t)):
        return "junior role"
    if years < 3 and SENIOR.search(t):
        return "senior role"
    if years < 7 and EXEC.search(t):
        return "executive role"
    return None


# ------------------------------------------------------------------ location

REMOTEISH = re.compile(r"remote|remoto|anywhere|telecommute|work from home|distributed|home[- ]based|teletrabajo",
                       re.I)
NO_PLACE = re.compile(r"^\s*(not specified|n/?a|unknown|\d+ locations?|multiple locations|various)?\s*$", re.I)


def record_mode(rec: dict) -> str | None:
    """remote | hybrid | onsite | office (a plain city: on-site or hybrid) | None (no idea)."""
    loc = rec.get("location") or ""
    wt = (rec.get("workplaceType") or "").lower()
    if rec.get("remote") is True or wt == "remote" or REMOTEISH.search(loc):
        return "remote"
    if wt == "hybrid" or re.search(r"hybrid|h[ií]brid", loc, re.I):
        return "hybrid"
    if wt in ("on-site", "onsite"):
        return "onsite"
    return None if NO_PLACE.match(loc) else "office"


def _city_in(city: str, text: str) -> bool:
    return bool(re.search(rf"(?<![a-z]){re.escape(fold(city))}(?![a-z])", fold(text)))


def place_fit(mode: str | None, location: str, plan: Plan, extra_countries=()) -> str | None:
    """'ok' (fits), 'unclear' (remote, but the posting doesn't say from where) or None (doesn't fit)."""
    countries, regions = find_places(location)
    countries |= set(extra_countries)
    if mode == "remote":
        if "remote" not in plan.modes:
            return None
        if "worldwide" in regions or countries & plan.countries:
            return "ok"
        if any(WORD_COVERS.get(r, {r}) & plan.region_keys for r in regions - {"worldwide"}):
            return "ok"
        return "unclear" if not countries and not regions else None
    wanted = {"hybrid": {"hybrid"}, "onsite": {"onsite"}, "office": {"hybrid", "onsite"}}.get(mode or "", set())
    if not wanted & plan.modes:
        return None
    if plan.city and _city_in(plan.city, location):
        return "ok"
    if not plan.city and plan.country and plan.country in countries:
        return "ok"
    return None


def acceptable(countries: set[str], regions: set[str], plan: Plan) -> bool:
    return bool("worldwide" in regions or countries & plan.countries
                or any(WORD_COVERS.get(r, {r}) & plan.region_keys for r in regions - {"worldwide"}))


ELIGIBILITY = re.compile(
    r"(?:authori[sz]ed|eligible|legally (?:able|allowed|authori[sz]ed)|right|permit(?:ted)?) to work in (?P<a>[^.;:\n]{2,60})|"
    r"(?:must|should|need to|needs to|required to|have to)\s+(?:currently\s+)?(?:be\s+)?(?:based|located|residing|reside|"
    r"live|living|resident)\s+(?:in|within)\s+(?P<b>[^.;:\n]{2,60})|"
    r"(?:only|solely)\s+(?:open to|accepting|considering|hiring)\s+(?:candidates|applicants|people)?\s*(?:based\s+|located\s+)?"
    r"(?:in|from)\s+(?P<c>[^.;:\n]{2,60})|"
    r"(?:debe|deber[aá]s|excluyente|indispensable)\s+(?:residir|vivir|estar radicad[oa]|estar ubicad[oa])\s+en\s+"
    r"(?P<d>[^.;:\n]{2,60})", re.I)
US_ONLY = re.compile(r"\bu\.?s\.? (?:citizen|citizenship|person)|green card|security clearance|active clearance|ts/sci",
                     re.I)


def eligibility_problem(text: str, plan: Plan) -> str | None:
    for m in ELIGIBILITY.finditer(text):
        where = next(g for g in m.groups() if g)
        countries, regions = find_places(where)
        if (countries or regions) and not acceptable(countries, regions, plan):
            return f"eligibility: \"{m.group(0)[:80].strip()}\""
    if plan.country != "United States" and (m := US_ONLY.search(text)):
        return f"eligibility: \"{m.group(0)}\""
    return None


GERMAN_TITLE = re.compile(r"\((?:m|w|f|d|x)\s*/\s*(?:m|w|f|d|x)(?:\s*/\s*(?:m|w|f|d|x))?\)|\b\w+:in\b|\b\w+\*in\b|"
                          r"entwickler|gesucht|mitarbeiter|berater|leiter|fachkraft|kauffrau|kaufmann|sachbearbeiter",
                          re.I)
FRENCH_TITLE = re.compile(r"\((?:h|f)\s*/\s*(?:h|f)\)|d[ée]veloppeu|ingénieur|chargée? de\b", re.I)


def language_problem(title: str, description: str, plan: Plan) -> str | None:
    from .match import lang_required
    if GERMAN_TITLE.search(title) and "german" not in plan.languages:
        return "posting for German speakers"
    if FRENCH_TITLE.search(title) and "french" not in plan.languages:
        return "posting for French speakers"
    lang = text_language(description)
    if lang and lang not in plan.languages:
        return f"posting written in {lang.title()}"
    others = "|".join(p for name, p in LANGUAGES.items() if name not in plan.languages)
    if others and (m := lang_required(others).search(f"{title}\n{description}")):
        return f"requires a language you don't list: \"{m.group(0)[:60]}\""
    return None


# ------------------------------------------------------------------ sources

def _index_chunks():
    from .atsindex import iter_chunks
    return iter_chunks()


def scan_index(plan: Plan, matcher: Matcher, log=print, chunks=None) -> list[dict]:
    """Index records whose title and location can fit, with their word score ('lex') and place fit."""
    hits, seen, total = [], set(), 0
    for part in (chunks if chunks is not None else _index_chunks()):
        for rec in part:
            total += 1
            title = rec.get("title") or ""
            if rec.get("is_recruiter") or not title:
                continue
            lex = matcher.score(title)
            if not lex or seniority_ok(title, rec.get("skill_level"), plan.years):
                continue
            mode = record_mode(rec)
            fit = place_fit(mode, rec.get("location") or "", plan)
            if fit is None or (fit == "unclear" and rec.get("ats") not in READABLE):
                continue
            key = (fold(rec.get("company") or ""), fold(title), fold(rec.get("location") or ""))
            if key in seen:
                continue
            seen.add(key)
            hits.append({"title": title, "company": rec.get("company") or "", "location": rec.get("location") or "",
                         "url": rec.get("url") or "", "ats": rec.get("ats") or "", "mode": mode, "fit": fit,
                         "lex": lex, "posted": rec.get("updated_at") or rec.get("first_seen") or ""})
    specific = [h for h in hits if h["lex"] >= 0.9]
    if len(specific) >= 300:  # enough titles that name the role's own words: drop job-word-only matches
        hits = specific
    log(f"  index: {total:,} postings, {len(hits):,} with a matching title and location")
    return hits


def title_close(lex: float, tfit: float) -> bool:
    """A title is close to the roles when it embeds near one of them, nearer still when it shares no word with
    them but the job word ('Applied Scientist' for 'Data Scientist')."""
    return tfit >= MIN_TITLE_FIT and (lex >= 0.9 or tfit >= CLOSE_TITLE_FIT)


def rank_titles(hits: list[dict], roles: list[str]) -> list[dict]:
    """Add 'tfit' (embedding similarity of the title to the closest role) and keep the close ones, best first."""
    from .semantic import title_fit
    hits = sorted(hits, key=lambda h: -h["lex"])
    titles = list(dict.fromkeys(h["title"] for h in hits))[:MAX_EMBED_TITLES]
    fits = dict(zip(titles, (float(x) for x in title_fit(titles, roles))))
    out = []
    for h in hits:
        t = fits.get(h["title"])
        if t is not None and title_close(h["lex"], t):
            out.append(h | {"tfit": t})
    return sorted(out, key=lambda h: (-(h["tfit"] + 0.05 * min(h["lex"], 2)), h["fit"] != "ok"))


def _balanced(hits: list[dict], limit: int) -> list[dict]:
    """The best `limit` hits, keeping up to a third for local (hybrid / on-site) jobs: remote ones are far more
    numerous and would otherwise take every slot."""
    local = [h for h in hits if h["mode"] != "remote"][:limit // 3]
    rest = [h for h in hits if h["mode"] == "remote"][:limit - len(local)]
    chosen = {id(h) for h in local + rest}
    return [h for h in hits if id(h) in chosen]


def read_postings(hits: list[dict], limit: int, log=print) -> list:
    from .atsindex import _detail
    todo = _balanced([h for h in hits if h["ats"] in READABLE], limit)
    jobs, closed = [], 0
    with cf.ThreadPoolExecutor(12) as ex:
        for h, job in zip(todo, ex.map(_detail, todo)):
            if job is None or len(job.description.split()) < 30:  # the index lags: the posting is gone
                closed += 1
                continue
            job.extra.update({"mode": h["mode"], "tfit": h["tfit"], "lex": h["lex"], "via": "index"})
            jobs.append(job)
    log(f"  read the best {len(todo)} postings in full: {len(jobs)} open, {closed} closed or unreadable")
    return jobs


def board_queries(roles: list[str], limit: int = 4) -> list[str]:
    """Search words for the job boards: each role without seniority words, plus its job word in English when the
    role is written in another language ('Contadora Pública' -> 'accountant')."""
    out = []
    for r in roles:
        clean = _clean_role(r)
        if clean:
            out.append(clean)
        toks = cvread.tokens(r)
        for group in cvread.head_groups(toks):
            english = cvread.HEADS[group].split()[0]
            if group in cvread.WEAK_HEADS or english in toks or (group == "build" and {"developer", "programmer"} & set(toks)):
                continue  # already in English
            if group == "build":  # tech words ("frontend", "data") are English already: keep them
                english = " ".join([t for t in toks if t not in cvread.STOP and t not in cvread.HEAD_OF]
                                   + ["engineer" if set(toks) & {"ingeniero", "ingeniera", "ingenieur", "engenheiro",
                                                                 "engenheira"} else "developer"])
            out.append(english)
    return list(dict.fromkeys(out))[:limit]


JOBICY_GEO = {"latam": "latam", "europe": "europe", "north-america": "usa", "asia": "apac", "oceania": "apac",
              "middle-east": "emea", "africa": "emea"}


def board_jobs(plan: Plan, log=print) -> list:
    """Remote job boards searched with the plan's roles (only when remote work is wanted)."""
    from . import sources
    if "remote" not in plan.modes:
        return []
    queries = board_queries(plan.roles)
    home = plan.country if plan.country in COUNTRIES else None
    geos = sorted({JOBICY_GEO[k] for k in plan.region_keys if k in JOBICY_GEO}) + ["anywhere"]
    calls = {
        "remotive": lambda: sources.remotive(queries),
        "himalayas": lambda: sources.himalayas(max_pages=2, queries=queries, country=home),
        "jobicy": lambda: sources.jobicy(tags=[q.lower() for q in queries], geos=geos),
        "workable": lambda: sources.workable(max_pages=2, queries=queries, location=home),
        "remoteok": sources.remoteok,
        "wwr": sources.weworkremotely,
    }
    if "latam" in plan.region_keys:
        calls["getonboard"] = lambda: sources.getonboard(queries=queries, categories=[])
    jobs = []
    with cf.ThreadPoolExecutor(len(calls)) as ex:
        futures = {ex.submit(f): name for name, f in calls.items()}
        for fut in cf.as_completed(futures):
            try:
                got = fut.result()
                jobs += got
            except Exception as e:  # one board being down must not stop the search
                log(f"  ! {futures[fut]}: {e}")
    log(f"  job boards: {len(jobs)} remote postings for {', '.join(queries) or 'your roles'}")
    return jobs


# ------------------------------------------------------------------ checks and ranking

def job_mode(job) -> str:
    from .match import NOT_REMOTE_TEXT, REMOTE_TEXT
    given = (job.extra or {}).get("mode") or ((job.extra or {}).get("workplace") or "").replace("on-site", "onsite")
    head = job.description[:3000]
    if given in ("hybrid", "onsite"):
        return given
    if job.remote or given == "remote" or REMOTEISH.search(job.location or ""):
        return "hybrid" if NOT_REMOTE_TEXT.search(head) and not REMOTE_TEXT.search(head) else "remote"
    if REMOTE_TEXT.search(head) and not NOT_REMOTE_TEXT.search(head):
        return "remote"
    if re.search(r"\bhybrid\b|h[ií]brid", head, re.I):
        return "hybrid"
    return given or "office"


def check(job, plan: Plan, matcher: Matcher) -> tuple[str | None, str | None, str]:
    """(problem or None, place fit, mode) for one posting."""
    from .match import salary_usd_year
    if (why := seniority_ok(job.title, None, plan.years)):
        return why, None, ""
    mode = job_mode(job)
    extra_countries = (job.extra or {}).get("countries") or []
    fit = place_fit(mode, job.location or "", plan, extra_countries)
    if fit is None:
        return f"location ({mode}: {job.location or 'not stated'})", None, mode
    if (why := language_problem(job.title, job.description, plan)):
        return why, fit, mode
    if (why := eligibility_problem(job.description, plan)):
        return why, fit, mode
    top = salary_usd_year(job)
    if plan.min_salary and top is not None and top < plan.min_salary:
        return f"pays at most ~USD {top:,.0f} a year", fit, mode
    return None, fit, mode


def _clamp(x: float) -> float:
    return max(0.0, min(1.0, x))


def rank(jobs: list, plan: Plan, matcher: Matcher, cv_pieces: list[str], log=print) -> tuple[list[dict], dict]:
    from .match import salary_usd_year
    from .semantic import cv_fit_texts, title_fit
    seen, unique = set(), []
    for j in jobs:
        key = (fold(j.company), fold(j.title))
        if key not in seen:
            seen.add(key)
            unique.append(j)
    missing = [j for j in unique if "tfit" not in (j.extra or {})]
    for j, t in zip(missing, title_fit([j.title for j in missing], plan.match_roles)):
        j.extra["tfit"] = float(t)
    dropped: dict[str, int] = {}
    kept = []
    for j in unique:
        lex = j.extra["lex"] if "lex" in j.extra else matcher.score(j.title)
        if not title_close(lex, j.extra["tfit"]):
            dropped["title too far from your roles"] = dropped.get("title too far from your roles", 0) + 1
            continue
        why, fit, mode = check(j, plan, matcher)
        if why:
            reason = why.split(":")[0].split(" (")[0]
            dropped[reason] = dropped.get(reason, 0) + 1
            continue
        kept.append((j, fit, mode))
    fits = cv_fit_texts([f"{j.title}. {j.description}" for j, _, _ in kept], cv_pieces)
    rows = []
    for (j, fit, mode), f in zip(kept, fits):
        t = j.extra["tfit"]
        top = salary_usd_year(j)
        score = (6 * _clamp((f["fit"] - 0.45) / 0.25) + 3 * _clamp((t - 0.55) / 0.4)
                 + (1.0 if fit == "ok" else 0))
        why = [f"matches {f['coverage']:.0%} of the posting", f"title fit {t:.2f}"]
        if fit == "unclear":
            why.append("the posting doesn't say from where you can work: check")
        if top:
            why.append(f"pays up to ~USD {top:,.0f}/year")
        rows.append({"score": round(score, 1), "title": j.title, "company": j.company, "location": j.location or "",
                     "mode": mode, "url": j.url, "source": j.source if j.extra.get("via") != "index" else
                     f"{j.source} (index)", "why": "; ".join(why), "posted": j.posted_at or "",
                     "cv_fit": round(f["fit"], 3), "title_fit": round(t, 3)})
    rows.sort(key=lambda r: -r["score"])
    log(f"  kept {len(rows)} postings that fit; dropped {sum(dropped.values())}")
    return rows, dropped


def title_only(hits: list[dict], plan: Plan, limit: int = 40) -> list[dict]:
    """Close titles on ATSs without a public posting API (Workday, iCIMS...): listed, not read."""
    rows = []
    for h in _balanced([h for h in hits if h["ats"] not in READABLE and h["fit"] == "ok"], 10 * limit):
        if language_problem(h["title"], "", plan):
            continue
        rows.append({"score": "", "tfit": h["tfit"], "title": h["title"], "company": h["company"],
                     "location": h["location"], "mode": h["mode"], "url": h["url"], "source": h["ats"],
                     "why": f"title fit {h['tfit']:.2f}; not read (open the link to check)", "posted": h["posted"]})
        if len(rows) >= limit:
            break
    return rows


# ------------------------------------------------------------------ report

def _seen(folder: Path) -> set[str]:
    f = folder / ".seen.json"
    try:
        return set(json.loads(f.read_text(encoding="utf-8")))
    except (OSError, ValueError):
        return set()


def write_report(folder: Path, plan: Plan, cv_name: str, rows: list[dict], listed: list[dict], dropped: dict,
                 elapsed: float) -> Path:
    seen = _seen(folder)
    for r in rows + listed:
        r["new"] = r["url"] not in seen
    (folder / ".seen.json").write_text(json.dumps(sorted(seen | {r["url"] for r in rows + listed})), encoding="utf-8")

    with open(folder / "results.csv", "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["list", "score", "new", "title", "company", "location", "mode", "source", "url", "why"])
        for name, items in (("checked", rows), ("title only", listed)):
            for r in items:
                w.writerow([name, r["score"], "yes" if r["new"] else "", r["title"], r["company"], r["location"],
                            r["mode"], r["source"], r["url"], r["why"]])

    e = html.escape

    def table(items: list[dict], first: str = "Score") -> str:
        if not items:
            return "<p class=muted>Nothing here this time.</p>"
        num = (lambda r: r["score"]) if first == "Score" else (lambda r: f"{r['tfit']:.2f}")
        body = "".join(
            f"<tr><td class=s>{num(r)}</td><td><a href=\"{e(r['url'])}\" target=_blank rel=noopener>{e(r['title'])}</a>"
            f"{' <span class=new>NEW</span>' if r['new'] else ''}<div class=muted>{e(r['why'])}</div></td>"
            f"<td>{e(r['company'])}</td><td>{e(r['location'][:80])}</td><td>{e(r['mode'])}</td>"
            f"<td class=muted>{e(r['source'])}</td></tr>" for r in items)
        return (f"<table><thead><tr><th>{first}</th><th>Job</th><th>Company</th><th>Location</th><th>Mode</th>"
                f"<th>Source</th></tr></thead><tbody>{body}</tbody></table>")

    plan_rows = "".join(f"<tr><th>{e(k)}</th><td>{e(v)}</td></tr>" for k, v in plan.summary())
    notes = "".join(f"<li>{e(n)}</li>" for n in plan.notes)
    more = f" The best {SHOW} are shown; results.csv has all of them." if len(rows) > SHOW else ""
    drops = ", ".join(f"{e(k)}: {v}" for k, v in sorted(dropped.items(), key=lambda kv: -kv[1]))
    page = f"""<!DOCTYPE html><html lang=en><head><meta charset=utf-8><title>jobbot: jobs for your CV</title>
<style>body{{font:14px/1.45 system-ui,sans-serif;margin:24px auto;max-width:1200px;padding:0 16px;color:#1f2933}}
h1{{font-size:22px;margin:0 0 4px}}h2{{font-size:17px;margin:28px 0 8px}}table{{border-collapse:collapse;width:100%}}
th,td{{text-align:left;vertical-align:top;padding:6px 8px;border-bottom:1px solid #e4e7eb}}thead th{{background:#f4f7fa}}
.s{{font-weight:600;color:#0f2d4a}}.muted{{color:#616e7c;font-size:12.5px}}a{{color:#1b5e8a}}
.new{{background:#1b5e8a;color:#fff;border-radius:3px;padding:0 4px;font-size:11px}}
.plan th{{width:190px;background:none;font-weight:600}}.plan{{max-width:900px}}</style></head><body>
<h1>Jobs for your CV</h1><p class=muted>{e(cv_name)} · {datetime.now():%Y-%m-%d %H:%M} · {elapsed:.0f}s ·
{len(rows)} checked, {len(listed)} listed by title</p>
<h2>What I searched for</h2><table class=plan>{plan_rows}</table>
{f'<ul>{notes}</ul>' if notes else ''}
<p class=muted>Change any of this in <code>preferences.yaml</code> (same folder) and run the search again.</p>
<h2>Read and checked against your CV ({len(rows)})</h2>
<p class=muted>Score 0-10: how much of each posting your CV covers, how close the title is to your roles, and whether
the location surely fits. Always read the posting before applying.{more}</p>{table(rows[:SHOW])}
<h2>Close titles not read ({len(listed)})</h2><p class=muted>From job systems without a public API (Workday, iCIMS,
BambooHR...): only the title and location are known. Title fit: 1 is the same title as one of your roles.</p>
{table(listed, "Title fit")}
<p class=muted>Dropped: {drops or 'none'}.</p></body></html>"""
    out = folder / "results.html"
    out.write_text(page, encoding="utf-8")
    return out


# ------------------------------------------------------------------ run

def run(folder: Path, read: int = 150, use_index: bool = True, use_boards: bool = True, log=None) -> Path:
    t0 = time.time()
    out_log = log or (lambda m: print(m, file=sys.stderr, flush=True))

    def log(m: str) -> None:
        out_log(f"[{time.time() - t0:4.0f}s] {m}")

    if not folder.is_dir():
        raise SearchError(f"Folder {folder} not found. Create it and put your CV inside.")
    try:
        cv_file = cvread.find_cv(folder)
        text = cvread.read_text(cv_file)
    except cvread.CVError as e:
        raise SearchError(str(e)) from e
    prefs = load_prefs(folder / PREFS_FILE)
    log(f"CV: {cv_file.name}")
    plan = build_plan(cvread.facts(text), prefs)
    for k, v in plan.summary():
        log(f"  {k}: {v}")
    for n in plan.notes:
        log(f"  ! {n}")

    matcher = Matcher(plan.roles, plan.skills)
    jobs, hits = [], []
    if use_index:
        log("Scanning the open job index (~55 MB, downloaded once a day)...")
        try:
            hits = rank_titles(scan_index(plan, matcher, log), plan.match_roles)
            jobs += read_postings(hits, read, log)
        except (requests.RequestException, OSError, EOFError, ValueError, KeyError) as e:
            log(f"  ! job index unavailable ({type(e).__name__}: {e}); searching the job boards only")
    if use_boards:
        log("Searching remote job boards...")
        jobs += board_jobs(plan, log)
    log("Checking each posting against your CV...")
    rows, dropped = rank(jobs, plan, matcher, cvread.cv_chunks(text), log)
    listed = title_only(hits, plan)
    out = write_report(folder, plan, cv_file.name, rows, listed, dropped, time.time() - t0)
    log(f"Done in {time.time() - t0:.0f}s: {len(rows)} jobs checked, {len(listed)} listed by title -> {out}")
    return out
