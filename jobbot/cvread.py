"""Read a CV file (PDF, DOCX, TXT, MD) and work out, without any model, what the quick search needs from it:
the roles the person has held, where they live, the languages they work in and their years of experience.

Everything here is a best guess from the text; `my-search/preferences.yaml` overrides any of it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from functools import lru_cache
from pathlib import Path

from .places import CITIES, find_places, fold, languages_in, text_language

CV_SUFFIXES = (".pdf", ".docx", ".txt", ".md")


class CVError(Exception):
    """A problem the user can fix (no CV, unreadable file); the message says how."""


def find_cv(folder: Path) -> Path:
    files = sorted((p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in CV_SUFFIXES
                    and not p.name.lower().startswith(("results", "readme", "preferences", "~$"))),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    if not files:
        raise CVError(f"No CV found in {folder}. Put your CV there as a PDF, DOCX, TXT or MD file and run again.")
    return files[0]


def read_text(path: Path) -> str:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        import pymupdf
        with pymupdf.open(path) as doc:
            text = "\n".join(page.get_text() for page in doc)
        if len(text.split()) < 30:
            raise CVError(f"{path.name} has almost no text (a scanned PDF?). Export it as a text PDF, or save it "
                          f"as DOCX or TXT, and run again.")
        return text
    if suffix == ".docx":
        from docx import Document
        doc = Document(str(path))
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append("  |  ".join(c.text for c in row.cells))
        return "\n".join(parts)
    return path.read_text(encoding="utf-8", errors="replace")


# ------------------------------------------------------------------ roles

# Words that name a job ("head nouns"), grouped; titles match when they share a group.
HEADS: dict[str, str] = {
    "build": "engineer ingeniero ingeniera ingenieur engenheiro engenheira developer programmer dev desarrollador "
             "desarrolladora programador programadora entwickler developpeur desenvolvedor",
    "scientist": "scientist cientifico cientifica wissenschaftler",
    "analyst": "analyst analista analyste analytiker",
    "designer": "designer disenador disenadora",
    "manager": "manager gerente jefe jefa responsable",
    "consultant": "consultant consultor consultora berater",
    "specialist": "specialist especialista",
    "architect": "architect arquitecto arquitecta",
    "administrator": "administrator administrador administradora",
    "accountant": "accountant contador contadora bookkeeper",
    "auditor": "auditor auditora",
    "nurse": "nurse enfermero enfermera",
    "teacher": "teacher tutor instructor profesor profesora docente educator maestro maestra",
    "lawyer": "lawyer attorney counsel abogado abogada paralegal",
    "technician": "technician tecnico tecnica",
    "coordinator": "coordinator coordinador coordinadora",
    "director": "director directora",
    "officer": "officer",
    "executive": "executive ejecutivo ejecutiva",
    "representative": "representative",
    "assistant": "assistant asistente auxiliar",
    "agent": "agent agente",
    "operator": "operator operador operadora",
    "writer": "writer copywriter redactor redactora",
    "editor": "editor editora",
    "researcher": "researcher investigador investigadora",
    "recruiter": "recruiter reclutador reclutadora",
    "marketer": "marketer",
    "strategist": "strategist estratega",
    "planner": "planner planificador planificadora",
    "buyer": "buyer comprador compradora",
    "tester": "tester",
    "owner": "owner",
    "advisor": "advisor adviser asesor asesora",
    "pharmacist": "pharmacist farmaceutico farmaceutica",
    "physician": "physician doctor medico medica",
    "therapist": "therapist terapeuta",
    "psychologist": "psychologist psicologo psicologa",
    "electrician": "electrician electricista",
    "mechanic": "mechanic mecanico",
    "driver": "driver chofer conductor",
    "cashier": "cashier cajero cajera",
    "cook": "chef cook cocinero cocinera",
    "translator": "translator traductor traductora interpreter",
    "secretary": "secretary secretario secretaria",
    "clerk": "clerk",
    "supervisor": "supervisor supervisora",
    "associate": "associate",
    "lead": "lead leader lider",
}
HEAD_OF = {w: group for group, words in HEADS.items() for w in words.split()}
WEAK_HEADS = {"lead", "associate", "owner"}  # count as the job word only when the title has no other one

# Two-word phrases first, so "machine learning engineer" and "ingeniero de datos" become comparable tokens.
PHRASES = [
    (r"machine[- ]learning", "ml"), (r"artificial intelligence|inteligencia artificial", "ai"),
    (r"aprendizaje automatico", "ml"), (r"front[- ]end", "frontend"), (r"back[- ]end", "backend"),
    (r"full[- ]stack", "fullstack"), (r"user experience", "ux"), (r"user interface", "ui"),
    (r"quality assurance", "qa"), (r"dev[- ]ops", "devops"), (r"site reliability", "sre"),
    (r"ciencia de datos", "data science"), (r"\bde datos\b", "data"), (r"\bdatos\b", "data"),
    (r"business intelligence", "bi"), (r"natural language processing", "nlp"), (r"computer vision", "vision"),
    (r"customer success", "customersuccess"), (r"product manager", "product manager"),
    (r"recursos humanos|human resources", "hr"), (r"\bai/ml\b|\bml/ai\b", "ai ml"), (r"\bui/ux\b|\bux/ui\b", "ui ux"),
]
STOP = set(("senior sr sr. junior jr jr. mid ssr semi semisenior principal staff head chief intern internship trainee "
            "i ii iii iv v 1 2 3 of the and de del la el los las y e en for to with in at on a an or o "
            "remote remoto hybrid hibrido onsite m w d f h x mwd wmd hf fh contract contractor freelance part time "
            "full temporary temp new grad graduate level entry experienced expert sobre para con").split())
_PHRASES = [(re.compile(p), f" {rep} ") for p, rep in PHRASES]
TOKEN = re.compile(r"[a-z0-9][a-z0-9+#]*(?:\.[a-z0-9]+)?")


def tokens(title: str, singular: bool = True) -> list[str]:
    """Comparable words of a title. singular=False keeps plurals, so 'Agents' in a CV sentence is not a job word."""
    return list(_tokens(title, singular))


@lru_cache(maxsize=100_000)
def _tokens(title: str, singular: bool) -> tuple[str, ...]:
    f = fold(title)
    for p, rep in _PHRASES:
        f = p.sub(rep, f)
    out = []
    for t in TOKEN.findall(f):
        if singular and t.endswith("s") and len(t) > 3 and t[:-1] in HEAD_OF:
            t = t[:-1]
        out.append(t)
    return tuple(out)


def head_groups(toks: list[str]) -> set[str]:
    groups = {HEAD_OF[t] for t in toks if t in HEAD_OF}
    strong = groups - WEAK_HEADS
    return strong or groups


DATES = re.compile(
    r"\b(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec|ene|abr|ago|dic|enero|febrero|marzo|abril|mayo|junio|"
    r"julio|agosto|septiembre|setiembre|octubre|noviembre|diciembre|january|february|march|april|june|july|august|"
    r"september|october|november|december)[a-z]*\.?\s*(?:de\s+)?(?:19|20)\d{2}\b|\b(?:19|20)\d{2}\b|"
    r"\b(?:present|current|now|today|actualidad|presente|actual|hoy|heute)\b", re.I)
SPLIT = re.compile(r"\s+[|·•–—]\s+|[|·•]|\s{3,}|\t|\s+-\s+|\s+@\s+|\s+at\s+|\s+en\s+|\s+/\s+|,\s+(?=[A-Z])")
BULLET = re.compile(r"^\s*[•\-*▪●◦‣▸►✓]\s")


def _title_like(frag: str) -> bool:
    words = frag.split()
    if not 1 <= len(words) <= 7 or frag.count("(") != frag.count(")") or re.search(r"[.!?;:]$|https?:|@", frag):
        return False
    long_words = [w for w in words if len(w) > 3 and w.isalpha()]
    upper = sum(w[0].isupper() for w in long_words)
    return len(words) <= 3 or not long_words or upper / len(long_words) >= 0.6


def guess_roles(text: str, limit: int = 4) -> list[str]:
    """Job titles the CV states (headline and experience entries), most prominent first."""
    scores: dict[tuple, float] = {}
    shown: dict[tuple, str] = {}
    lines = [l for l in text.splitlines() if l.strip()]
    for i, line in enumerate(lines[:250]):
        if BULLET.match(line):
            continue
        for frag in SPLIT.split(DATES.sub("  ", line)):
            frag = re.sub(r"\s+", " ", frag).strip(" ,-–—:()[]")
            if not frag or not _title_like(frag):
                continue
            toks = tokens(frag, singular=False)
            if not head_groups(toks):
                continue
            key = tuple(sorted(t for t in toks if t not in STOP))
            scores[key] = scores.get(key, 0.0) + 1.0 / (1 + i / 12)
            shown.setdefault(key, frag)
    ranked = sorted(scores, key=scores.get, reverse=True)
    out: list[str] = []
    for key in ranked:
        if len(out) >= limit:
            break
        out.append(shown[key])
    return out


# ------------------------------------------------------------------ location, languages, years

def guess_location(text: str) -> tuple[str | None, str | None]:
    """(country, city) from the CV's header lines, e.g. 'Rosario, Argentina' -> ('Argentina', 'Rosario')."""
    lines = [l for l in text.splitlines() if l.strip()][:15]
    for line in lines:
        for frag in re.split(r"\s+[|·•–—]\s+|[|·•]|\s{3,}|\t", line):
            if "@" in frag or "http" in frag or len(frag) > 80:
                continue
            countries, _ = find_places(frag)
            if len(countries) != 1:
                continue
            country = next(iter(countries))
            f = fold(frag)
            city = next((c for c in sorted(CITIES, key=len, reverse=True)
                         if re.search(rf"(?<![a-z]){re.escape(c)}(?![a-z])", f)), None)
            if city:
                return country, city.title()
            head = frag.split(",")[0].strip()
            if "," in frag and 0 < len(head.split()) <= 3 and not find_places(head)[0]:
                return country, head
            return country, None
    return None, None


LEVEL = re.compile(r"native|fluent|proficien|bilingual|advanced|intermediate|basic|conversational|\b[abc][12]\b|"
                   r"nativo|nativa|fluido|avanzado|intermedio|basico|bilingue|lengua materna|toeic|toefl|ielts|cambridge",
                   re.I)
HEADING = re.compile(r"^\s*(languages?|language skills|idiomas?|lenguas|langues|sprachen|linguas)\b", re.I)


def guess_languages(text: str) -> set[str]:
    """Languages the CV says the person speaks (its Languages section, or lines like 'German: B2'),
    plus the language the CV is written in."""
    lines = text.splitlines()
    found: set[str] = set()
    for i, line in enumerate(lines):
        if HEADING.match(fold(line)):
            found |= languages_in(" ".join([line] + lines[i + 1:i + 5]))
        elif LEVEL.search(fold(line)) and len(line) < 160:
            found |= languages_in(line)
    if (lang := text_language(text)):
        found.add(lang)
    return found


RANGE = re.compile(r"(?:\b[a-z]{3,10}\.?\s*(?:de\s+)?)?((?:19|20)\d{2})\s*(?:-|–|—|to|a|hasta|until)\s*"
                   r"(?:[a-z]{3,10}\.?\s*(?:de\s+)?)?((?:19|20)\d{2}|present|current|now|today|actualidad|presente|"
                   r"actual|hoy)", re.I)
SCHOOL = re.compile(r"universi|bachelor|degree|licenciatura|college|school|escuela|master|maestria|phd|doctorado|"
                    r"\bgrado\b|diploma|course|curso|education|educacion|formacion|estudios|student|estudiante",
                    re.I)


def guess_years(text: str, today: date | None = None) -> int | None:
    """Years since the earliest job start the CV shows (date ranges, ignoring education lines)."""
    now = (today or date.today()).year
    starts = []
    for line in text.splitlines():
        if SCHOOL.search(fold(line)):
            continue
        for m in RANGE.finditer(line):
            start = int(m.group(1))
            if 1970 <= start <= now:
                starts.append(start)
    return max(0, now - min(starts)) if starts else None


@dataclass
class CVFacts:
    text: str
    roles: list[str] = field(default_factory=list)
    country: str | None = None
    city: str | None = None
    languages: set[str] = field(default_factory=set)
    years: int | None = None


def facts(text: str, today: date | None = None) -> CVFacts:
    country, city = guess_location(text)
    return CVFacts(text=text, roles=guess_roles(text), country=country, city=city,
                   languages=guess_languages(text), years=guess_years(text, today))


def cv_chunks(text: str) -> list[str]:
    """Sentence-sized pieces of the CV for semantic matching (wrapped PDF lines joined back)."""
    from .semantic import chunks
    joined = re.sub(r"\n(?=[a-z(,&])", " ", text)
    return chunks(joined, max_chunks=150)
