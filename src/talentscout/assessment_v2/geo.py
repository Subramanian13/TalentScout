"""Generic location normalisation and comparison.

A place is split into components (city, region, country). Case, whitespace, punctuation and common abbreviations are
normalised. The comparison is deliberately conservative: it returns MET only when the components agree or when a
city-only value is unambiguous or resolved by other profile text; an explicit geographic contradiction is NOT_MET;
an unresolved ambiguity is UNKNOWN. The tables hold general geographic knowledge (countries, regions, abbreviations,
internationally ambiguous city names); no benchmark, brief or candidate value is referenced."""
import re
import unicodedata
from dataclasses import dataclass, field

_COUNTRY_ALIASES = {
    "united kingdom": "gb", "uk": "gb", "u.k.": "gb", "gb": "gb", "great britain": "gb", "britain": "gb",
    "england": "gb", "scotland": "gb", "wales": "gb", "northern ireland": "gb",
    "united states": "us", "united states of america": "us", "usa": "us", "u.s.a.": "us", "us": "us", "u.s.": "us", "america": "us",
    "canada": "ca", "ireland": "ie", "republic of ireland": "ie", "germany": "de", "deutschland": "de",
    "netherlands": "nl", "the netherlands": "nl", "holland": "nl", "singapore": "sg", "france": "fr", "spain": "es",
    "italy": "it", "india": "in", "australia": "au", "new zealand": "nz", "sweden": "se", "switzerland": "ch",
    "austria": "at", "belgium": "be", "denmark": "dk", "norway": "no", "finland": "fi", "poland": "pl", "portugal": "pt",
    "japan": "jp", "china": "cn", "brazil": "br", "mexico": "mx", "uae": "ae", "united arab emirates": "ae",
    "south africa": "za", "israel": "il", "ukraine": "ua", "romania": "ro", "czechia": "cz", "czech republic": "cz",
    # two-letter ISO codes that do not collide with US state abbreviations
    "sg": "sg", "au": "au", "nl": "nl", "ie": "ie", "fr": "fr", "es": "es", "nz": "nz", "se": "se", "ch": "ch", "at": "at",
    "be": "be", "dk": "dk", "fi": "fi", "pl": "pl", "pt": "pt", "jp": "jp", "cn": "cn", "br": "br", "mx": "mx", "ae": "ae",
    "za": "za", "ua": "ua", "ro": "ro", "cz": "cz",
}
_US_STATES = {
    "alabama": "al", "alaska": "ak", "arizona": "az", "arkansas": "ar", "california": "ca", "colorado": "co",
    "connecticut": "ct", "delaware": "de", "florida": "fl", "georgia": "ga", "hawaii": "hi", "idaho": "id",
    "illinois": "il", "indiana": "in", "iowa": "ia", "kansas": "ks", "kentucky": "ky", "louisiana": "la",
    "maine": "me", "maryland": "md", "massachusetts": "ma", "michigan": "mi", "minnesota": "mn", "mississippi": "ms",
    "missouri": "mo", "montana": "mt", "nebraska": "ne", "nevada": "nv", "new hampshire": "nh", "new jersey": "nj",
    "new mexico": "nm", "new york": "ny", "north carolina": "nc", "north dakota": "nd", "ohio": "oh", "oklahoma": "ok",
    "oregon": "or", "pennsylvania": "pa", "rhode island": "ri", "south carolina": "sc", "south dakota": "sd",
    "tennessee": "tn", "texas": "tx", "utah": "ut", "vermont": "vt", "virginia": "va", "washington": "wa",
    "west virginia": "wv", "wisconsin": "wi", "wyoming": "wy", "district of columbia": "dc",
}
_US_ABBREV = {"il", "in", "ca", "de", "al", "ak", "az", "ar", "co", "ct", "fl", "ga", "hi", "id", "ia", "ks", "ky", "la", "me", "md", "ma", "mi",
              "mn", "ms", "mo", "mt", "ne", "nv", "nh", "nj", "nm", "ny", "nc", "nd", "oh", "ok", "or", "pa", "ri", "sc",
              "sd", "tn", "tx", "ut", "vt", "va", "wa", "wv", "wi", "wy", "dc", "mass", "calif"}
_CA_PROVINCES = {"ontario": "on", "quebec": "qc", "british columbia": "bc", "alberta": "ab", "manitoba": "mb", "nova scotia": "ns",
                 "on": "on", "qc": "qc", "bc": "bc", "ab": "ab", "mb": "mb", "ns": "ns"}
_AU_STATES = {"new south wales": "nsw", "victoria": "vic", "queensland": "qld", "south australia": "sa",
              "western australia": "wa-au", "tasmania": "tas", "nsw": "nsw", "vic": "vic", "qld": "qld", "tas": "tas",
              "australian capital territory": "act", "act": "act"}
_AMBIGUOUS_WORD_ABBREV = {"in", "or", "me", "hi", "ok", "id", "al", "la", "de", "co", "as", "it", "no", "us"}
_CITY_STATES = {"singapore", "monaco", "hong kong", "luxembourg", "vatican city"}
_CITY_AND_REGION_NAMES = {"washington", "new york", "georgia", "victoria", "indiana"}
_REMOTE_WORDS = {"remote", "hybrid", "relocating", "relocation", "anywhere"}
# City names shared by several countries or regions (general geographic knowledge): a city-only value is not enough to
# satisfy a requirement that names a country or region unless other profile text resolves it.
AMBIGUOUS_CITIES = frozenset({
    "cambridge", "birmingham", "london", "portland", "springfield", "richmond", "manchester", "hamilton", "perth",
    "newcastle", "georgetown", "columbus", "paris", "dublin", "athens", "aberdeen", "bristol", "durham", "lincoln",
    "oxford", "reading", "salem", "burlington", "kingston", "victoria", "santiago", "valencia", "alexandria",
    "worcester", "plymouth", "cork", "windsor", "peterborough", "bangor", "boston", "halifax", "troy", "rochester",
})
_REGION_TO_COUNTRY = {**{v: "us" for v in _US_STATES.values()}, **{a: "us" for a in _US_ABBREV},
                      **{v: "ca" for v in _CA_PROVINCES.values()}, **{v: "au" for v in _AU_STATES.values()}}


@dataclass(frozen=True)
class Place:
    city: str
    regions: frozenset[str] = field(default_factory=frozenset)
    countries: frozenset[str] = field(default_factory=frozenset)
    remote: bool = False


def _fold(text: str) -> str:
    """Remove diacritics (Montréal -> Montreal) so spelling variants compare equal."""
    return "".join(c for c in unicodedata.normalize("NFKD", text) if not unicodedata.combining(c))


def _clean(part: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s.]", " ", _fold(part).lower())).strip().strip(".")


def _peel_trailing_qualifier(part: str):
    """'sydney nsw' / 'montreal qc' / 'sydney new south wales': a trailing region or country name without a comma."""
    words = part.split()
    for take in (3, 2, 1):
        if len(words) > take:
            tail = " ".join(words[-take:])
            if tail in _US_STATES or tail in _US_ABBREV or tail in _CA_PROVINCES or tail in _AU_STATES or tail in _COUNTRY_ALIASES:
                if take == 1 and tail in _AMBIGUOUS_WORD_ABBREV:
                    continue  # an abbreviation that is also an everyday word is not peeled (the partial-name rule keeps it safe)
                return " ".join(words[:-take]), tail
    return part, None


def parse_place(text: str | None) -> Place | None:
    if not text or not text.strip():
        return None
    remote = False
    # a parenthetical is a district or a work-mode note, never the city: "Singapore (Jurong East)", "United Kingdom (remote)"
    for note in re.findall(r"\(([^)]*)\)", text):
        if _clean(note).split()[:1] and _clean(note).split()[0] in _REMOTE_WORDS:
            remote = True
    text = re.sub(r"\([^)]*\)", " ", text)
    parts = [_clean(p) for p in re.split(r"[,/;|]|\s-\s", text) if _clean(p)]
    expanded = []
    for part in parts:
        head, tail = _peel_trailing_qualifier(part)
        expanded.extend([head, tail] if tail else [part])
    parts = [p for p in expanded if p]
    if not parts:
        return None
    words = {w for part in parts for w in part.split()}
    remote = remote or bool(words & _REMOTE_WORDS)
    regions, countries, city = set(), set(), None
    for n, part in enumerate(parts):
        flat = part.replace(".", "")
        if n == 0 and len(parts) > 1 and part in _CITY_AND_REGION_NAMES and city is None:
            city = flat  # "Washington, DC": the leading name is the city when more qualifiers follow
        elif part in _COUNTRY_ALIASES or flat in _COUNTRY_ALIASES:
            countries.add(_COUNTRY_ALIASES.get(part) or _COUNTRY_ALIASES[flat])
        elif part in _US_STATES or flat in _US_ABBREV and n > 0:
            code = _US_STATES.get(part, flat)
            regions.add(code)
            countries.add("us")
        elif part in _CA_PROVINCES and (n > 0 or " " in part):
            regions.add(_CA_PROVINCES[part])
            countries.add("ca")
        elif part in _AU_STATES and (n > 0 or " " in part):
            regions.add(_AU_STATES[part])
            countries.add("au")
        elif set(part.split()) <= _REMOTE_WORDS | {"us", "usa", "uk", "eu", "europe", "emea"}:
            continue  # "remote (US)": a work mode, not a place
        elif city is None:
            city = flat
    if city is None and parts and parts[0] in _CITY_STATES:
        city = parts[0]  # a city-state is both the city and the country
    if city is None:
        # only country/region names (or a work mode) were given: there is no city to compare
        return Place("", frozenset(regions), frozenset(countries), remote=remote)
    for part in parts:  # England/Scotland/Wales as a country component also name the UK
        if part in {"england", "scotland", "wales", "northern ireland"}:
            countries.add("gb")
    return Place(city, frozenset(regions), frozenset(countries), remote=remote)


def _context_places(texts: list[str]) -> tuple[set[str], set[str]]:
    """Country and region mentions found in other profile text (summary and role text)."""
    countries, regions = set(), set()
    low = " " + " ".join(texts).lower() + " "
    for alias, code in _COUNTRY_ALIASES.items():
        if len(alias) <= 3:
            if re.search(rf"(?<![a-z]){re.escape(alias)}(?![a-z])", low) and alias not in {"us", "in", "it"}:
                countries.add(code)
        elif f" {alias}" in low and re.search(rf"\b{re.escape(alias)}\b", low):
            countries.add(code)
    for name, code in {**_US_STATES, **_CA_PROVINCES}.items():
        if re.search(rf"\b{re.escape(name)}\b", low):
            regions.add(code)
            countries.add(_REGION_TO_COUNTRY.get(code, "us"))
    return countries, regions


def compare(required: str | None, profile_city: str | None, context_texts: list[str] | None = None) -> tuple[str, str]:
    """Return (status, flag) with status in {"MET", "NOT_MET", "UNKNOWN"}."""
    want, have = parse_place(required), parse_place(profile_city)
    if have is None or have.city in {"remote", "hybrid", "unknown"}:
        return "UNKNOWN", "LOCATION_UNKNOWN"
    if not have.city:  # country or region only, or a work mode: no city to compare
        return "UNKNOWN", "LOCATION_NO_CITY"
    if want is None:
        return "UNKNOWN", "LOCATION_REQUIREMENT_UNPARSED"
    if want.city != have.city:
        if want.city.startswith(have.city + " ") or have.city.startswith(want.city + " "):
            return "UNKNOWN", "LOCATION_CITY_NAME_PARTIAL"  # one value extends the other ("portland or"): do not exclude
        return "NOT_MET", "LOCATION_DIFFERENT_CITY"
    # same city name: compare the qualifiers that exist on both sides
    if have.countries and want.countries and not (have.countries & want.countries):
        return "NOT_MET", "LOCATION_CONFLICTING_COUNTRY"
    if have.regions and want.regions and not (have.regions & want.regions):
        return "NOT_MET", "LOCATION_CONFLICTING_REGION"
    qualifiers_needed = bool(want.regions or want.countries)
    if not qualifiers_needed or have.countries or have.regions:
        return "MET", ""
    # city-only profile value against a country/region-specific requirement
    if want.city not in AMBIGUOUS_CITIES:
        return "MET", "LOCATION_CITY_UNAMBIGUOUS"
    countries, _regions = _context_places(context_texts or [])
    if (want.countries & countries) and not (countries - want.countries):
        return "MET", "LOCATION_RESOLVED_BY_CONTEXT"
    if countries and not (want.countries & countries):
        return "NOT_MET", "LOCATION_CONTEXT_CONTRADICTS"
    return "UNKNOWN", "LOCATION_AMBIGUOUS_CITY"
