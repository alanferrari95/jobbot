"""Places and languages for the quick search (`jobbot search`).

Recognizes countries, regions and big cities in free-text job locations ("Remote - US", "Berlin, Germany (hybrid)",
"Barberton, OH", "LATAM"), maps a region a user names ("europe", "latam") to its countries, and knows which
languages a country works in. Plain data plus a few lookups; nothing here touches the network.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache


def fold(s: str) -> str:
    """Lowercase without accents, so 'São Paulo', 'Sao Paulo' and 'SÃO PAULO' compare equal."""
    return unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode().lower()


# country: (region, extra names, languages spoken at work there)
COUNTRIES: dict[str, tuple[str, list[str], list[str]]] = {
    # Latin America and the Caribbean
    "Argentina": ("latam", [], ["spanish"]),
    "Bolivia": ("latam", [], ["spanish"]),
    "Brazil": ("latam", ["brasil"], ["portuguese"]),
    "Chile": ("latam", [], ["spanish"]),
    "Colombia": ("latam", [], ["spanish"]),
    "Costa Rica": ("latam", [], ["spanish"]),
    "Cuba": ("latam", [], ["spanish"]),
    "Dominican Republic": ("latam", ["republica dominicana"], ["spanish"]),
    "Ecuador": ("latam", [], ["spanish"]),
    "El Salvador": ("latam", [], ["spanish"]),
    "Guatemala": ("latam", [], ["spanish"]),
    "Honduras": ("latam", [], ["spanish"]),
    "Mexico": ("latam", [], ["spanish"]),
    "Nicaragua": ("latam", [], ["spanish"]),
    "Panama": ("latam", [], ["spanish"]),
    "Paraguay": ("latam", [], ["spanish"]),
    "Peru": ("latam", [], ["spanish"]),
    "Puerto Rico": ("latam", [], ["spanish", "english"]),
    "Uruguay": ("latam", [], ["spanish"]),
    "Venezuela": ("latam", [], ["spanish"]),
    # North America
    "United States": ("north-america", ["usa", "united states of america", "estados unidos", "eeuu", "ee.uu."],
                      ["english"]),
    "Canada": ("north-america", [], ["english", "french"]),
    # Europe
    "Albania": ("europe", [], []),
    "Austria": ("europe", ["osterreich"], ["german"]),
    "Belgium": ("europe", ["belgique", "belgie", "belgica"], ["french", "dutch"]),
    "Bosnia and Herzegovina": ("europe", ["bosnia"], []),
    "Bulgaria": ("europe", [], []),
    "Croatia": ("europe", ["hrvatska"], []),
    "Cyprus": ("europe", [], ["greek"]),
    "Czechia": ("europe", ["czech republic"], ["czech"]),
    "Denmark": ("europe", ["danmark"], ["danish"]),
    "Estonia": ("europe", [], []),
    "Finland": ("europe", ["suomi"], ["finnish"]),
    "France": ("europe", ["francia"], ["french"]),
    "Germany": ("europe", ["deutschland", "alemania"], ["german"]),
    "Greece": ("europe", [], ["greek"]),
    "Hungary": ("europe", ["magyarorszag"], ["hungarian"]),
    "Iceland": ("europe", [], []),
    "Ireland": ("europe", ["irlanda"], ["english"]),
    "Italy": ("europe", ["italia"], ["italian"]),
    "Latvia": ("europe", [], []),
    "Lithuania": ("europe", [], []),
    "Luxembourg": ("europe", [], ["french", "german"]),
    "Malta": ("europe", [], ["english"]),
    "Moldova": ("europe", [], []),
    "Montenegro": ("europe", [], []),
    "Netherlands": ("europe", ["the netherlands", "holland", "nederland", "paises bajos", "holanda"], ["dutch"]),
    "North Macedonia": ("europe", ["macedonia"], []),
    "Norway": ("europe", ["norge", "noruega"], ["norwegian"]),
    "Poland": ("europe", ["polska", "polonia"], ["polish"]),
    "Portugal": ("europe", [], ["portuguese"]),
    "Romania": ("europe", [], ["romanian"]),
    "Serbia": ("europe", [], []),
    "Slovakia": ("europe", [], []),
    "Slovenia": ("europe", [], []),
    "Spain": ("europe", ["espana"], ["spanish"]),
    "Sweden": ("europe", ["sverige", "suecia"], ["swedish"]),
    "Switzerland": ("europe", ["schweiz", "suisse", "suiza"], ["german", "french", "italian"]),
    "Ukraine": ("europe", ["ucrania"], ["ukrainian"]),
    "United Kingdom": ("europe", ["uk", "u.k.", "great britain", "britain", "england", "scotland", "wales",
                                  "northern ireland", "reino unido"], ["english"]),
    # Middle East
    "Israel": ("middle-east", [], ["hebrew"]),
    "Jordan": ("middle-east", [], ["arabic"]),
    "Lebanon": ("middle-east", [], ["arabic"]),
    "Qatar": ("middle-east", [], ["arabic"]),
    "Saudi Arabia": ("middle-east", ["ksa"], ["arabic"]),
    "Turkey": ("middle-east", ["turkiye"], ["turkish"]),
    "United Arab Emirates": ("middle-east", ["uae", "u.a.e."], ["arabic"]),
    # Africa
    "Egypt": ("africa", [], ["arabic"]),
    "Ghana": ("africa", [], ["english"]),
    "Kenya": ("africa", [], ["english"]),
    "Morocco": ("africa", ["marruecos"], ["arabic", "french"]),
    "Nigeria": ("africa", [], ["english"]),
    "Rwanda": ("africa", [], ["english"]),
    "South Africa": ("africa", [], ["english"]),
    "Tunisia": ("africa", [], ["arabic", "french"]),
    "Uganda": ("africa", [], ["english"]),
    # Asia
    "Bangladesh": ("asia", [], []),
    "China": ("asia", [], ["mandarin"]),
    "Hong Kong": ("asia", [], ["mandarin", "english"]),
    "India": ("asia", [], ["english", "hindi"]),
    "Indonesia": ("asia", [], ["indonesian"]),
    "Japan": ("asia", ["japon"], ["japanese"]),
    "Malaysia": ("asia", [], ["english"]),
    "Pakistan": ("asia", [], ["english"]),
    "Philippines": ("asia", ["filipinas"], ["english"]),
    "Singapore": ("asia", [], ["english"]),
    "South Korea": ("asia", ["korea", "republic of korea"], ["korean"]),
    "Sri Lanka": ("asia", [], ["english"]),
    "Taiwan": ("asia", [], ["mandarin"]),
    "Thailand": ("asia", [], ["thai"]),
    "Vietnam": ("asia", ["viet nam"], ["vietnamese"]),
    # Oceania
    "Australia": ("oceania", [], ["english"]),
    "New Zealand": ("oceania", ["nueva zelanda"], ["english"]),
}

# Big cities that job locations often name without their country.
CITIES: dict[str, str] = {
    **dict.fromkeys(["new york", "nyc", "san francisco", "los angeles", "seattle", "boston", "chicago", "austin",
                     "denver", "atlanta", "miami", "dallas", "houston", "san diego", "philadelphia", "phoenix",
                     "portland", "washington dc", "washington, dc", "palo alto", "mountain view", "menlo park",
                     "sunnyvale", "silicon valley", "bay area", "pittsburgh", "minneapolis", "detroit", "nashville",
                     "salt lake city", "raleigh", "charlotte", "st. louis", "baltimore", "las vegas"],
                    "United States"),
    **dict.fromkeys(["toronto", "vancouver", "montreal", "ottawa", "calgary", "edmonton", "waterloo"], "Canada"),
    **dict.fromkeys(["mexico city", "ciudad de mexico", "cdmx", "guadalajara", "monterrey"], "Mexico"),
    **dict.fromkeys(["bogota", "medellin", "cali", "barranquilla"], "Colombia"),
    **dict.fromkeys(["buenos aires", "rosario", "mendoza", "la plata"], "Argentina"),
    **dict.fromkeys(["sao paulo", "rio de janeiro", "belo horizonte", "curitiba", "florianopolis", "porto alegre",
                     "recife", "campinas", "brasilia"], "Brazil"),
    **dict.fromkeys(["santiago de chile", "valparaiso"], "Chile"),
    "lima": "Peru", "montevideo": "Uruguay", "quito": "Ecuador", "guayaquil": "Ecuador", "caracas": "Venezuela",
    "panama city": "Panama", "santo domingo": "Dominican Republic", "guatemala city": "Guatemala",
    "asuncion": "Paraguay", "san juan": "Puerto Rico",
    **dict.fromkeys(["london", "manchester", "edinburgh", "glasgow", "bristol", "birmingham", "leeds", "belfast",
                     "oxford", "brighton", "liverpool", "newcastle"], "United Kingdom"),
    **dict.fromkeys(["dublin", "cork", "galway", "limerick"], "Ireland"),
    **dict.fromkeys(["madrid", "barcelona", "valencia", "sevilla", "seville", "malaga", "bilbao", "zaragoza",
                     "palma"], "Spain"),
    **dict.fromkeys(["lisbon", "lisboa", "porto", "braga", "coimbra"], "Portugal"),
    **dict.fromkeys(["paris", "lyon", "toulouse", "marseille", "nantes", "lille", "bordeaux", "grenoble"],
                    "France"),
    **dict.fromkeys(["berlin", "munich", "munchen", "hamburg", "frankfurt", "cologne", "koln", "stuttgart",
                     "dusseldorf", "leipzig", "dresden", "nuremberg", "nurnberg", "hannover", "bonn", "karlsruhe"],
                    "Germany"),
    **dict.fromkeys(["amsterdam", "rotterdam", "the hague", "den haag", "utrecht", "eindhoven", "delft"],
                    "Netherlands"),
    **dict.fromkeys(["brussels", "bruxelles", "antwerp", "ghent", "leuven"], "Belgium"),
    **dict.fromkeys(["zurich", "geneva", "geneve", "basel", "lausanne", "bern", "zug"], "Switzerland"),
    **dict.fromkeys(["vienna", "wien", "graz", "linz"], "Austria"),
    **dict.fromkeys(["milan", "milano", "rome", "roma", "turin", "torino", "bologna", "florence", "firenze",
                     "naples", "napoli"], "Italy"),
    **dict.fromkeys(["warsaw", "warszawa", "krakow", "wroclaw", "gdansk", "poznan", "lodz", "katowice"], "Poland"),
    **dict.fromkeys(["prague", "praha", "brno"], "Czechia"),
    "budapest": "Hungary", "bucharest": "Romania", "bucuresti": "Romania", "cluj": "Romania", "sofia": "Bulgaria",
    "athens": "Greece", "zagreb": "Croatia", "belgrade": "Serbia", "ljubljana": "Slovenia", "bratislava": "Slovakia",
    **dict.fromkeys(["stockholm", "gothenburg", "goteborg", "malmo"], "Sweden"),
    "oslo": "Norway", "copenhagen": "Denmark", "kobenhavn": "Denmark", "aarhus": "Denmark", "helsinki": "Finland",
    "tallinn": "Estonia", "riga": "Latvia", "vilnius": "Lithuania", "kyiv": "Ukraine", "kiev": "Ukraine",
    "lviv": "Ukraine", "luxembourg city": "Luxembourg", "valletta": "Malta", "reykjavik": "Iceland",
    "istanbul": "Turkey", "ankara": "Turkey", "tel aviv": "Israel", "jerusalem": "Israel", "haifa": "Israel",
    "dubai": "United Arab Emirates", "abu dhabi": "United Arab Emirates", "riyadh": "Saudi Arabia",
    "jeddah": "Saudi Arabia", "doha": "Qatar", "cairo": "Egypt", "lagos": "Nigeria", "nairobi": "Kenya",
    "cape town": "South Africa", "johannesburg": "South Africa", "casablanca": "Morocco", "accra": "Ghana",
    **dict.fromkeys(["bangalore", "bengaluru", "mumbai", "delhi", "new delhi", "gurgaon", "gurugram", "noida",
                     "hyderabad", "chennai", "pune", "kolkata", "ahmedabad", "kochi", "jaipur"], "India"),
    **dict.fromkeys(["tokyo", "osaka", "kyoto", "yokohama", "fukuoka"], "Japan"),
    **dict.fromkeys(["seoul", "pangyo", "busan", "seongnam"], "South Korea"),
    **dict.fromkeys(["beijing", "shanghai", "shenzhen", "hangzhou", "guangzhou", "chengdu", "suzhou"], "China"),
    "taipei": "Taiwan", "hsinchu": "Taiwan",
    **dict.fromkeys(["manila", "makati", "cebu", "taguig", "quezon city"], "Philippines"),
    "jakarta": "Indonesia", "kuala lumpur": "Malaysia", "bangkok": "Thailand", "ho chi minh city": "Vietnam",
    "hanoi": "Vietnam", "karachi": "Pakistan", "lahore": "Pakistan", "islamabad": "Pakistan", "dhaka": "Bangladesh",
    "colombo": "Sri Lanka",
    **dict.fromkeys(["sydney", "melbourne", "brisbane", "perth", "adelaide", "canberra"], "Australia"),
    **dict.fromkeys(["auckland", "wellington", "christchurch"], "New Zealand"),
}

US_STATES = ("AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND "
             "OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC").split()
US_STATE_NAMES = ["california", "texas", "florida", "new jersey", "massachusetts", "illinois", "pennsylvania",
                  "colorado", "arizona", "ohio", "michigan", "north carolina", "virginia", "washington state",
                  "oregon", "minnesota", "tennessee", "utah", "maryland", "wisconsin", "missouri", "indiana",
                  "connecticut", "kentucky", "alabama", "louisiana", "south carolina", "nevada", "iowa", "kansas"]
CA_PROVINCES = "ON BC QC AB MB NS SK NB NL PE".split()
CA_PROVINCE_NAMES = ["ontario", "british columbia", "quebec", "alberta", "manitoba", "nova scotia", "saskatchewan"]

# Region words as job locations write them -> region key.
REGION_WORDS: list[tuple[str, str]] = [
    # "Anywhere in the U.S." is not worldwide: "anywhere" counts only when no place follows it.
    (r"world ?wide|anywhere in the world|anywhere(?! (in|within|across)\b)|global(ly)?|international|all countries|"
     r"todo el mundo", "worldwide"),
    (r"latam|lat am|latin ?america|latinoamerica|america latina|south america|sudamerica|central america|"
     r"centroamerica|caribbean", "latam"),
    (r"\bamericas\b", "americas"),
    (r"north america|\bnamer\b|\bnoram\b|norteamerica", "north-america"),
    (r"\bemea\b", "emea"),
    (r"europe|european union|\beu\b|\beea\b|europa", "europe"),
    (r"\bapac\b|asia[- ]pacific|\bapj\b", "apac"),
    (r"\basia\b", "asia"),
    (r"middle east|\bmena\b", "middle-east"),
    (r"\bafrica\b", "africa"),
    (r"oceania|australasia", "oceania"),
]

# A region a user may write in preferences.yaml -> the region keys it covers.
REGION_GROUPS: dict[str, set[str]] = {
    "worldwide": {"worldwide"},
    "latam": {"latam"},
    "americas": {"latam", "north-america"},
    "north-america": {"north-america"},
    "europe": {"europe"},
    "emea": {"europe", "middle-east", "africa"},
    "apac": {"asia", "oceania"},
    "asia": {"asia"},
    "middle-east": {"middle-east"},
    "africa": {"africa"},
    "oceania": {"oceania"},
}
REGION_ALIASES = {
    "anywhere": "worldwide", "global": "worldwide", "world": "worldwide", "mundo": "worldwide", "todo el mundo": "worldwide",
    "latin america": "latam", "south america": "latam", "latinoamerica": "latam", "sudamerica": "latam",
    "america latina": "latam", "na": "north-america", "north america": "north-america", "norteamerica": "north-america",
    "eu": "europe", "europa": "europe", "eea": "europe", "asia-pacific": "apac", "asia pacific": "apac",
    "middle east": "middle-east", "mena": "middle-east",
}
# The region keys that a region word in a job location stands for (e.g. "Americas" covers latam and north-america).
WORD_COVERS: dict[str, set[str]] = {"americas": {"latam", "north-america"}, "emea": {"europe", "middle-east", "africa"},
                                    "apac": {"asia", "oceania"}}

LANGUAGES: dict[str, str] = {
    "english": r"english|ingl[eé]s",
    "spanish": r"spanish|espa[nñ]ol|castellano",
    "portuguese": r"portuguese|portugu[eéê]s",
    "german": r"german|deutsch|alem[aá]n",
    "french": r"french|fran[cç]ais|franc[eé]s",
    "italian": r"italian|italiano",
    "dutch": r"dutch|nederlands|holand[eé]s",
    "polish": r"polish|polski|polaco",
    "japanese": r"japanese|japon[eé]s",
    "mandarin": r"mandarin|chinese|cantonese|chino",
    "korean": r"korean|coreano",
    "hebrew": r"hebrew|hebreo",
    "arabic": r"arabic|[aá]rabe",
    "russian": r"russian|ruso",
    "turkish": r"turkish|turco",
    "swedish": r"swedish|sueco",
    "danish": r"danish|dan[eé]s",
    "norwegian": r"norwegian|noruego",
    "finnish": r"finnish|finland[eé]s",
    "czech": r"czech|checo",
    "hungarian": r"hungarian|h[uú]ngaro",
    "romanian": r"romanian|rumano",
    "greek": r"greek|griego",
    "ukrainian": r"ukrainian|ucraniano",
    "hindi": r"hindi",
    "vietnamese": r"vietnamese|vietnamita",
    "thai": r"\bthai\b|tailand[eé]s",
    "indonesian": r"indonesian|bahasa",
}


def _alts(names: list[str]) -> str:
    return "|".join(re.escape(n) for n in sorted(set(names), key=len, reverse=True))


@lru_cache(maxsize=1)
def _patterns():
    countries = []
    for name, (_, extra, _) in COUNTRIES.items():
        names = [fold(name)] + [n for n in extra if n not in ("uk", "u.k.", "usa", "uae", "u.a.e.", "ksa")]
        countries.append((name, re.compile(rf"(?<![a-z])({_alts(names)})(?![a-z])")))
    cities = re.compile(rf"(?<![a-z])({_alts(list(CITIES))})(?![a-z])")
    upper = re.compile(r"(?<![A-Za-z])(US|USA|U\.S\.A?\.?|UK|U\.K\.|UAE|KSA)(?![A-Za-z])")
    states = re.compile(rf",\s*({'|'.join(US_STATES)})\b(?!\.\w)")
    state_names = re.compile(rf"(?<![a-z])({_alts(US_STATE_NAMES)})(?![a-z])")
    provinces = re.compile(rf",\s*({'|'.join(CA_PROVINCES)})\b")
    province_names = re.compile(rf"(?<![a-z])({_alts(CA_PROVINCE_NAMES)})(?![a-z])")
    regions = [(re.compile(p), key) for p, key in REGION_WORDS]
    return countries, cities, upper, states, state_names, provinces, province_names, regions


UPPER_CODES = {"US": "United States", "USA": "United States", "UK": "United Kingdom", "U.K.": "United Kingdom",
               "UAE": "United Arab Emirates", "KSA": "Saudi Arabia"}


def find_places(text: str) -> tuple[set[str], set[str]]:
    """(countries, region keys) named in a location text. Region keys include 'worldwide'."""
    countries, regions = _find_places(text or "")
    return set(countries), set(regions)


@lru_cache(maxsize=200_000)  # job locations repeat a lot ("Remote", "London"): the index scan reads ~100k of them
def _find_places(text: str) -> tuple[frozenset[str], frozenset[str]]:
    countries_p, cities_p, upper_p, states_p, state_names_p, prov_p, prov_names_p, regions_p = _patterns()
    f = fold(text)
    found: set[str] = set()
    for name, p in countries_p:
        if p.search(f):
            found.add(name)
    for m in cities_p.finditer(f):
        found.add(CITIES[m.group(1)])
    for m in upper_p.finditer(text or ""):
        code = m.group(1).replace(".", "").upper()
        found.add(UPPER_CODES.get(code, "United States" if code.startswith("US") else "United Kingdom"))
    if not found - {"United States"}:  # ", IN" is Indiana unless another country is named ("Bangalore, IN")
        if states_p.search(text or "") or state_names_p.search(f):
            found.add("United States")
    if prov_p.search(text or "") or prov_names_p.search(f):
        found.add("Canada")
    regions = {key for p, key in regions_p if p.search(f)}
    if not found and re.search(r"any (location|country)|cualquier (lugar|pais)", f):  # with a country: within it
        regions.add("worldwide")
    if "Mexico" in found and re.search(r"new mexico", f):
        found.discard("Mexico")
        found.add("United States")
    return frozenset(found), frozenset(regions)


def region_of(country: str | None) -> str | None:
    return COUNTRIES[country][0] if country in COUNTRIES else None


def country_named(text: str) -> str | None:
    """The one country a short answer names ('Madrid, Spain' -> Spain, 'CDMX' -> Mexico), else None."""
    found, _ = find_places(text)
    return sorted(found)[0] if len(found) == 1 else None


def languages_of(country: str | None) -> set[str]:
    return set(COUNTRIES[country][2]) if country in COUNTRIES else set()


def language_named(word: str) -> str | None:
    f = fold(word).strip()
    for name, pattern in LANGUAGES.items():
        if re.fullmatch(rf"(?:{fold(pattern)})", f) or f == name:
            return name
    return None


def languages_in(text: str) -> set[str]:
    f = fold(text)
    return {name for name, pattern in LANGUAGES.items() if re.search(rf"\b(?:{fold(pattern)})\b", f)}


STOPWORDS = {
    "english": "the and of to for with you we our is are will in on as be this that your have",
    "spanish": "el la los las de y en que con para por una un es del se su tu nuestro nuestra trabajo",
    "portuguese": "o os as de e em que com para por uma um do da voce nao nossa trabalho sao",
    "german": "der die das und ist mit fur wir sie ein eine zu von auf den dem bei unsere du ihre",
    "french": "le la les et de des en pour avec vous nous est une un du au sur dans votre notre",
    "italian": "il la le e di per con un una che sono del della nostro siamo nel alla",
    "dutch": "de het een en van voor met je wij zijn op is te bij ons jouw wat",
}
_STOP = {lang: set(words.split()) for lang, words in STOPWORDS.items()}


def text_language(text: str, sample: int = 2500) -> str | None:
    """The language a text is written in, from its most common words; None when unclear or too short."""
    words = re.findall(r"[a-z]+", fold(text[:sample]))
    if len(words) < 40:
        return None
    counts = {lang: sum(w in stop for w in words) for lang, stop in _STOP.items()}
    best, n = max(counts.items(), key=lambda kv: kv[1])
    second = max(v for k, v in counts.items() if k != best)
    return best if n >= 8 and n >= 1.5 * second else None


def region_key(word: str) -> str | None:
    """'Europe' -> 'europe', 'LATAM' -> 'latam', 'world' -> 'worldwide'; None if it is not a region."""
    f = fold(word).strip()
    f = REGION_ALIASES.get(f, f)
    return f if f in REGION_GROUPS else None
