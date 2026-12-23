"""Conservative, public first-party store qualification. No Instagram scraping.

Only explicit public shop/address evidence is accepted. A search snippet
alone never certifies a website or a location. Existing contact scanner's
DNS-pinned HTTPS, robots and byte limits apply.
"""
import json
import http.client
import ssl
import re
import unicodedata
from functools import lru_cache
from concurrent.futures import ThreadPoolExecutor, wait
from html.parser import HTMLParser
from urllib.parse import urlsplit, urljoin, unquote
from urllib.robotparser import RobotFileParser

from .region_catalog import REGIONS, REGION_CODES
from .multilingual_relevance import (PRODUCT_TERMS, RETAIL_TERMS_EXTRA, CONTACT_TERMS_EXTRA,
    EXCLUDED_TERMS_EXTRA, any_term, schema_type, structured_query_product)
from .published_contacts import VisibleContacts, CONTACT_PATH
from .contact_enrichment import (
    business_host, public_address, safe_get, USER_AGENT, MAX_ROBOTS_BYTES, ContactLinks,
)

# City aliases only where geography is unambiguous enough to set a search scope.
CITIES = {
    "warsaw": ("PL", "Warszawa"), "warszawa": ("PL", "Warszawa"), "varşova": ("PL", "Warszawa"),
    "prague": ("CZ", "Praha"), "praha": ("CZ", "Praha"), "budapest": ("HU", "Budapest"),
    "bucharest": ("RO", "București"), "bucurești": ("RO", "București"),
    "athens": ("GR", "Αθήνα"), "αθήνα": ("GR", "Αθήνα"), "kyiv": ("UA", "Київ"), "київ": ("UA", "Київ"),
    "dortmund": ("DE", "Dortmund"), "istanbul": ("TR", "İstanbul"), "izmir": ("TR", "İzmir"),
    "ankara": ("TR", "Ankara"), "moscow": ("RU", "Москва"), "moskova": ("RU", "Москва"), "москва": ("RU", "Москва"),
    "saint petersburg": ("RU", "Санкт-Петербург"), "санкт-петербург": ("RU", "Санкт-Петербург"),
    "berlin": ("DE", "Berlin"), "munich": ("DE", "München"), "münchen": ("DE", "München"),
    "hamburg": ("DE", "Hamburg"), "cologne": ("DE", "Köln"), "köln": ("DE", "Köln"),
    "frankfurt": ("DE", "Frankfurt"), "düsseldorf": ("DE", "Düsseldorf"),
    "duisburg": ("DE", "Duisburg"), "stuttgart": ("DE", "Stuttgart"),
    "paris": ("FR", "Paris"), "london": ("GB", "London"), "londra": ("GB", "London"),
    "amsterdam": ("NL", "Amsterdam"), "rotterdam": ("NL", "Rotterdam"),
    "vienna": ("AT", "Wien"), "wien": ("AT", "Wien"), "viyana": ("AT", "Wien"),
    "zurich": ("CH", "Zürich"), "zürich": ("CH", "Zürich"),
    "madrid": ("ES", "Madrid"), "barcelona": ("ES", "Barcelona"),
    "milan": ("IT", "Milano"), "milano": ("IT", "Milano"), "rome": ("IT", "Roma"),
    "roma": ("IT", "Roma"), "dubai": ("AE", "Dubai"), 
    "brussels": ("BE", "Bruxelles"), "bruxelles": ("BE", "Bruxelles"),
}
COUNTRY_NAMES = {
    "TR": ("turkey","türkiye","turkiye","tr"), "RU": ("russia","rusya","россия","russian federation","ru"),
    "DE": ("germany", "deutschland", "almanya", "de"),
    "FR": ("france", "fransa", "fr"), "GB": ("united kingdom", "uk", "gb", "england"),
    "NL": ("netherlands", "nederland", "nl", "hollanda"),
    "BE": ("belgium", "belgië", "belgique", "be"), "AT": ("austria", "österreich", "at"),
    "CH": ("switzerland", "schweiz", "suisse", "ch"), "ES": ("spain", "españa", "es"),
    "IT": ("italy", "italia", "it"), "US": ("united states", "usa", "us"),
    "AE": ("united arab emirates", "uae", "ae"), "SA": ("saudi arabia", "sa"),
}
for _code,_tr,_en,_local,_language in REGIONS:
    COUNTRY_NAMES[_code] = tuple(dict.fromkeys((*COUNTRY_NAMES.get(_code,()),_tr,_en,_local,_code)))

RETAIL = (
    "магазин", "салон", "бутик", "шоурум", "магазин одежды", "свадебный салон",

    "boutique", "retail store", "clothing store", "dress shop", "bridal shop",
    "bridal store", "our store", "visit our", "visit us", "our showroom", "showroom",
    "geschäft", "laden", "brautmodengeschäft", "brautmodenstore", "abendmodengeschäft",
    "boutiqu", "magasin", "winkel", "bruidswinkel", "negozio", "tienda",
    "mağaza", "show room", "store location", "öffnungszeiten", "opening hours",
    "rendez-vous", "termin buchen", "book an appointment", "stockists",
)
EXCLUDES = (
    "online only", "online-only", "nur online", "no physical store",
    "alterations only", "schneiderei für änderungen", "job vacancies", "job listings",
    "auction house", "classified ads", "business directory", "company directory",
)
MAKER_ONLY = ("our own designs only", "exclusively our own", "ausschließlich eigene", "nur eigene kollektion")
CONTACT_PATHS = ("kontakt", "contact", "impressum", "store", "boutique", "standort", "location", "about", "über-uns", "over-ons", "contatti", "contacto", "berlin")
# Only address-sized text with a postal code directly adjacent to the city,
# not a city appearing in marketing or a list of service areas.
POSTAL = r"(?:\d{2}-\d{3}|[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}|\d{4,6}(?:\s?[A-Z]{2})?)"
STREET = re.compile(r"(?:[\w.-]+(?:strasse|str\.|platz|weg|gasse|damm|laan|straat|allee)|\b(?:street|road|avenue|rue|via|calle|boulevard|улица|ул\.|проспект|переулок|caddesi|sokak|ulica|ul\.|aleja|strada|náměstí|nám\.|utca)\b)[\w .,-]{0,45}?\d{1,5}[a-z]?\b", re.I)
_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="store-check")


def fold(value):
    return "".join(c for c in unicodedata.normalize("NFKD", str(value or "").casefold())
                   if not unicodedata.combining(c))


def word(value, term):
    return bool(re.search(r"(?<!\w)" + re.escape(fold(term)) + r"(?!\w)", fold(value)))


@lru_cache(maxsize=1024)
def effective_scope(country, city, query):
    if city:
        key = next((value for name, value in CITIES.items() if fold(name) == fold(city)), None)
        if key and country == "OTHER":
            return key
        return country, city
    possible = set(value for name, value in CITIES.items()
                   if word(query, name) and country in ("OTHER", value[0]))
    if len(possible) == 1:
        return next(iter(possible))
    if country == "OTHER":
        explicit = {code for code, names in COUNTRY_NAMES.items()
                    if any(len(name) > 3 and word(query, name) for name in names)}
        if len(explicit) == 1:
            return next(iter(explicit)), ""
    return country, ""


def country_code(value):
    text = fold(value if not isinstance(value, dict) else value.get("name"))
    return next((code for code, names in COUNTRY_NAMES.items() if text in map(fold, names)), "")


def city_matches(actual, wanted):
    if not wanted:
        return True
    if fold(actual) == fold(wanted):
        return True
    a = next((v for k,v in CITIES.items() if fold(k)==fold(actual)), None)
    b = next((v for k,v in CITIES.items() if fold(k)==fold(wanted)), None)
    return bool(a and a == b)


class PublicPage(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.text = []
        self.json_text = []
        self.objects = []
        self.skip = 0
        self.ld = False
        self.links = []
        self._anchor = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "script":
            self.ld = attrs.get("type","").lower() == "application/ld+json"
            self.json_text = []
            self.skip += 1
        elif tag in ("style","noscript","template"):
            self.skip += 1
        elif tag == "a" and not self.skip:
            self._anchor = [attrs.get("href",""), ""]
        elif tag in ("br","p","div","li","address","h1","h2","h3","footer","section") and not self.skip:
            self.text.append("\n")

    def handle_endtag(self, tag):
        if tag == "script":
            if self.ld:
                try:
                    self.objects.append(json.loads("".join(self.json_text)))
                except (ValueError, TypeError):
                    pass
            self.ld = False
            self.skip = max(0,self.skip-1)
        elif tag in ("style","noscript","template"):
            self.skip = max(0,self.skip-1)
        elif tag == "a" and self._anchor:
            self.links.append(tuple(self._anchor))
            self._anchor = None
        elif tag in ("p","div","li","address","h1","h2","h3","footer","section") and not self.skip:
            self.text.append("\n")

    def handle_data(self, data):
        if self.ld:
            self.json_text.append(data)
        if not self.skip:
            self.text.append(data)
            if self._anchor:
                self._anchor[1] += data

    def nodes(self):
        stack = list(self.objects)
        while stack:
            value = stack.pop()
            if isinstance(value, list):
                stack.extend(value)
            elif isinstance(value, dict):
                yield value
                stack.extend(v for v in value.values() if isinstance(v, (dict,list)))

    @property
    def visible(self):
        return " ".join("".join(self.text).split())


def physical_address(page, country, city):
    for node in page.nodes():
        if not schema_type(node, ("Store","ClothingStore","LocalBusiness","BridalShop","Organization","PostalAddress")):
            continue
        address = node if schema_type(node, ("PostalAddress",)) else node.get("address")
        if not isinstance(address,dict):
            continue
        actual = str(address.get("addressLocality") or "").strip()
        street = str(address.get("streetAddress") or "").strip()
        postal = str(address.get("postalCode") or "").strip()
        cc = country_code(address.get("addressCountry"))
        if not cc:
            cc,_ = effective_scope("OTHER",actual,"")
            if cc=="OTHER": cc=""
        if actual and street and postal and re.search(r"\d",street) and city_matches(actual,city) and (country=="OTHER" or cc==country):
            return {"city":actual[:100],"country":cc or "OTHER","address":f"{street}, {postal} {actual}"[:300]}
    # For plaintext Imprint/contact pages use a postal code plus city
    # AND a nearby street + building number. Do not match mere Berlin mentions.
    names = [city] if city else []
    if city:
        names += [k for k,v in CITIES.items() if city_matches(v[1],city)]
    else:
        names = list(CITIES)
    content = fold(page.visible)
    for name in dict.fromkeys(names):
        if not name:
            continue
        pattern = r"(?<!\w)" + POSTAL + r"\s*[, ]\s*" + re.escape(fold(name)) + r"(?!\w)"
        for match in re.finditer(pattern,content,re.I):
            near = content[max(0,match.start()-125):match.start()]
            street_match = STREET.search(near)
            if not street_match:
                continue
            inferred, display = effective_scope("OTHER",name,"")
            if inferred == "OTHER":
                cc = next((c for c,variants in COUNTRY_NAMES.items() if any(word(content,t) for t in variants if len(t)>3)), "")
            else:
                cc = inferred
            if country!="OTHER" and cc!=country:
                continue
            return {"city":display[:100],"country":cc or "OTHER","address":(street_match.group().strip()+", "+match.group()).strip()[:300]}
    return None


def verify_site(link, country, city, terms, query=""):
    """Check at most three first-party pages, TLS/DNS pinned and robots-safe."""
    host = business_host(link)
    if not host:
        return None
    try:
        ip = public_address(host)
        base = "https://" + host
        code, robots, kind = safe_get(host,ip,"/robots.txt",MAX_ROBOTS_BYTES)
        if code not in (200,404) or (code==200 and "text/plain" not in kind):
            return None
        policy = RobotFileParser()
        policy.set_url(base+"/robots.txt")
        policy.parse(robots.splitlines() if code==200 else [])
        landing=urlsplit(link).path or "/"
        paths = list(dict.fromkeys([landing,"/"]))
        seen=set()
        address = product_url = retail_url = None
        clothing_store = False
        product_pages = []
        location_terms = (*COUNTRY_NAMES.get(country, ()), city,
                          *[n for n,v in CITIES.items() if v[0]==country and city_matches(v[1],city)])
        found = {}
        excluded = False
        while paths and len(seen)<3:
            path=paths.pop(0)
            if path in seen or not policy.can_fetch(USER_AGENT,base+path):
                continue
            seen.add(path)
            try:
                status,html,media=safe_get(host,ip,path)
            except (ValueError,OSError,TimeoutError,UnicodeError,ssl.SSLError,http.client.HTTPException):
                continue  # A broken optional contact page must not discard a verified shop.
            if status!=200 or "text/html" not in media:
                continue
            p=PublicPage();p.feed(html)
            url=base+path
            if any_term(p.visible, EXCLUDES+MAKER_ONLY+EXCLUDED_TERMS_EXTRA):
                excluded=True
            if any_term(p.visible, tuple(terms)+PRODUCT_TERMS):
                product_url=product_url or url
            if any_term(p.visible, RETAIL+RETAIL_TERMS_EXTRA) or any(
                schema_type(x, ("Store","ClothingStore","LocalBusiness","BridalShop")) for x in p.nodes()):
                retail_url=retail_url or url
            clothing_store = clothing_store or any(schema_type(x, ("ClothingStore","BridalShop")) for x in p.nodes())
            if query:
                product_pages.append((p,url))
            if not address:
                addr=physical_address(p,country,city)
                if addr:
                    address=dict(addr,address_url=url)
            contacts=ContactLinks(url,host);contacts.feed(html)
            visible=VisibleContacts(is_contact_page=bool(CONTACT_PATH.search(path)) or any_term(unquote(path),CONTACT_TERMS_EXTRA))
            visible.feed(html)
            published=visible.get_contacts()
            for field,value in (
                ("email",contacts.email or published.get("email","")),
                ("phone_number",contacts.phone or published.get("phone_number","")),
                ("whatsapp_number",contacts.whatsapp),
                ("instagram",contacts.instagram),
            ):
                if value and not found.get(field):
                    found[field]=value
                    found["instagram_source" if field=="instagram" else {
                        "email":"email_source_url","phone_number":"phone_source_url",
                        "whatsapp_number":"whatsapp_source_url"}[field]]=url
            # Prefer explicit links; no arbitrary cross-site crawl or redirect.
            opts=[]
            for href,label in p.links:
                target=urlsplit(urljoin(url,href))
                if target.scheme=="https" and target.hostname==host and target.port in (None,443):
                    link_path=target.path or "/"
                    if len(link_path)<500 and link_path not in seen and (any(x in fold(unquote(link_path)+" "+label) for x in CONTACT_PATHS) or any_term(unquote(link_path)+" "+label,CONTACT_TERMS_EXTRA)):
                        opts.append(link_path)
            for target in sorted(set(opts),key=lambda x: (not any(t in fold(x) for t in ("kontakt","contact","impressum","standort","location")),len(x))):
                if target not in paths:
                    paths.append(target)
            if address and product_url and retail_url and all(found.get(x) for x in ("email","phone_number","whatsapp_number","instagram")):
                break
        if not product_url and clothing_store and address:
            product_url=next((url for page,url in product_pages
                if structured_query_product(page, query, (*location_terms,address["city"]))),None)
        if excluded or not (address and product_url and retail_url):
            return None
        return {**address,"kind":"website","product_url":product_url,"retail_url":retail_url,
                **found}
    except (ValueError,OSError,TimeoutError,UnicodeError,TypeError,AttributeError):
        return None


def verify_many(links,country,city,terms,query=""):
    futures={_POOL.submit(verify_site,link,country,city,terms,query):link for link in set(links)}
    done,waiting=wait(futures,timeout=9)
    results={}
    for future in done:
        try:
            results[futures[future]]=future.result()
        except Exception:
            results[futures[future]]=None
    for future in waiting:
        future.cancel()
    return results
