"""Manager-triggered batches of Google web results using Serper's third-party API.

No Google HTML scraping, no Instagram login or DM. Each request processes at
most one provider page and saves the unconsumed results for the next request.
The UI continues requests until 5 NEW prospects or its safety cap is reached.
"""
import json
import logging
import os
from datetime import timedelta
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen
from urllib.parse import urlencode

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from .region_catalog import REGION_CODES, REGION_LANGUAGES
from .multilingual_relevance import PRODUCT_TERMS, RETAIL_TERMS_EXTRA, EXCLUDED_TERMS_EXTRA, any_term, query_matches
from .guided_search import canonical_store_url, clean_title, google_url_for
from .models import GuidedSearch, GuidedSearchHit, Prospect, COUNTRIES
from .research import RETAIL_TERMS, draft_for
from .store_identity import instagram_matches, lock_discovery
from .store_verification import effective_scope, word, city_matches, verify_many, RETAIL, CITIES, COUNTRY_NAMES

LOGGER = logging.getLogger(__name__)
SERPER_ENDPOINT = "https://google.serper.dev/search"
PAGE_SIZE = 20
BATCH_SIZE = 5
# Search results are not all potential wholesale buyers. Ignore known
# directories, aggregators and mass-market marketplaces, not boutiques.
NON_RETAILER_HOSTS = {
    "yelp.com", "top10berlin.de", "tripadvisor.com", "trustpilot.com",
    "yellowpages.com", "pagesjaunes.fr", "gelbeseiten.de", "11880.com",
    "zalando.de", "en.zalando.de", "aboutyou.de", "en.aboutyou.de",
    "next.de", "etsy.com", "amazon.de",
    "top10berlin.de", "golocal.de", "meinestadt.de", "11880.com",
    "dasoertliche.de", "dastelefonbuch.de", "werkenntdenbesten.de",
    "cylex.de", "gelbeseiten.de", "branchen-info.net",
    "tureng.com", "yandex.com", "yandex.ru", "yandex.com.tr", "yelp.de",
    "dict.cc", "linguee.com", "wikipedia.org", "reverso.net", "pons.com",
    "pinterest.de", "reddit.com", "ebay.de", "kleinanzeigen.de",
    "amazon.co.uk", "amazon.fr", "amazon.nl", "zalando.com",
    "monster.com", "therealreal.com", "tumblr.com", "editorialist.com",
    "dillards.com", "nordstrom.com", "davidsbridal.com", "augusta-auction.com",
    "merhabamap.com", "thecelebritydresses.com",
}
MAX_PAGES = 30  # ordinary web pages only
SEARCH_PROVIDER = "SERPER_WEB"
LEGACY_PROVIDER = "SERPER"
INSTAGRAM_PROVIDER = "SERPER_IG_WEB"
SITE_CHECK_LIMIT = 6
# A fashion-related word alone does not establish an occasionwear retailer.
OCCASIONWEAR_TERMS = (
    "вечерние платья", "вечернее платье", "свадебные платья", "свадебное платье", "свадебный салон", "платья", "gece elbisesi",
    "evening dress", "evening gown", "eveningwear", "evening wear", "bridal",
    "wedding dress", "wedding gown", "gown",
    "formal dress", "formal wear", "formalwear", "occasionwear", "occasion wear",
    "cocktail dress", "prom dress", "ball dress", "abendkleid", "abendmode",
    "brautmode", "brautkleid", "festkleid", "festmode", "ballkleid",
    "festliche kleider", "cocktailkleid", "galakleid",
    "robe de soirée", "robe de mariage", "robe de mariée", "robe de ceremon",
    "robe de cérémonie", "avondjurk", "bruidsmode", "galajurk", "vestido de fiesta",
    "vestido de novia", "abiti da cerimonia", "abito da sposa", "abiye", "gelinlik",
)

COUNTRY_EN = {
    "DE": "Germany", "FR": "France", "GB": "United Kingdom",
    "US": "United States", "NL": "Netherlands", "BE": "Belgium",
    "AT": "Austria", "CH": "Switzerland", "ES": "Spain",
    "IT": "Italy", "AE": "United Arab Emirates", "SA": "Saudi Arabia",
}
SEARCH_LANG = {
    "DE": "de", "FR": "fr", "GB": "en", "US": "en", "NL": "nl",
    "BE": "fr", "AT": "de", "CH": "de", "ES": "es",
    "IT": "it", "AE": "en", "SA": "en",
}


class SearchUnavailable(Exception):
    pass


def is_configured():
    return bool(os.environ.get("SERPER_API_KEY", "").strip())


def search_phrase(query, country, city=""):
    return " ".join(x for x in (
        (query or "").strip(), ((city or "").strip() if city and not word(query, city) else ""),
        (COUNTRY_EN.get(country, "") if COUNTRY_EN.get(country) and not word(query, COUNTRY_EN[country]) else "")
    ) if x)


def _fetch_serper_page(api_key, query, country, city, page, *, search_region=""):
    if not 1 <= page <= MAX_PAGES:
        raise SearchUnavailable("Arama için erişilebilir sonuç sayfası sınırına ulaşıldı.")
    # Normal Google queries are supported by the existing free account.
    region = search_region or country
    phrase = query.strip() if search_region else search_phrase(query, country, city)
    payload = json.dumps({
        "q": phrase,
        "num": PAGE_SIZE, "page": page,
        **({"gl": "uk" if region == "GB" else region.lower()} if region in REGION_CODES else {}),
        "hl": SEARCH_LANG.get(region, REGION_LANGUAGES.get(region, "en")),
    }).encode("utf-8")
    request = Request(
        SERPER_ENDPOINT,
        data=payload,
        method="POST",
        headers={
            "X-API-KEY": api_key,
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "MoliApp/1.0",
        },
    )
    try:
        with urlopen(request, timeout=15) as response:
            data = json.load(response)
    except HTTPError as exc:
        if exc.code == 400:
            raise SearchUnavailable("Arama servisi sorguyu veya seçilen konumu kabul etmedi." if search_region else "Arama servisi bu aramayı kabul etmedi. Normal arama kelimeleri kullanın.") from exc
        if exc.code == 429:
            raise SearchUnavailable("Arama servisi kota veya hız sınırına ulaştı.") from exc
        if exc.code in (401, 403):
            raise SearchUnavailable("Arama API anahtarı geçersiz ya da kullanım izni yok.") from exc
        raise SearchUnavailable("Arama servisine ulaşılamadı. Servis ayarlarını kontrol edin.") from exc
    except (URLError, TimeoutError, ValueError, OSError) as exc:
        raise SearchUnavailable("Arama servisine bağlanılamadı; tekrar deneyebilirsiniz.") from exc
    items = data.get("organic", [])
    if not isinstance(items, list):
        raise SearchUnavailable("Arama servisi beklenmeyen bir sonuç biçimi döndürdü.")
    return items[:PAGE_SIZE]


def verification_scope(search):
    # Search origin and the location requested in the text are separate.
    # If the text names no known place, verify shops in the selected region.
    country,city=effective_scope(search.country,search.city,search.query)
    return (search.search_region,"") if country=="OTHER" and search.search_region else (country,city)


def _precheck(search, item):
    if not isinstance(item, dict):
        return None
    link = str(item.get("link") or "").strip()
    canonical = canonical_store_url(link)
    if not canonical:
        return None
    from urllib.parse import urlsplit
    host = (urlsplit(canonical).hostname or "").lower()
    if host in NON_RETAILER_HOSTS or any(host.endswith("." + blocked) for blocked in NON_RETAILER_HOSTS):
        return None
    title = clean_title(item.get("title"), canonical)
    snippet = str(item.get("snippet") or "").strip()[:1000]
    # Use evidence visible in the title/snippet rather than assuming an
    # unrelated site is a store solely because the user searched for shops.
    raw_title = str(item.get("title") or "").casefold()
    evidence = (raw_title + " " + snippet).casefold()
    country, city = verification_scope(search)
    location_terms = (*COUNTRY_NAMES.get(country, ()), city,
                      *[n for n,v in CITIES.items() if v[0]==country and city_matches(v[1],city)])
    known_product = any(term in evidence for term in OCCASIONWEAR_TERMS) or any_term(evidence, PRODUCT_TERMS)
    query_product = query_matches(evidence, search.query, location_terms)
    if not (known_product or query_product):
        return None
    # Reject obvious search/listicle results, without excluding legitimate
    # boutiques merely because they mention several brands or products.
    generic_titles = (
        "top 10 best ", "10 best ", "best 10 ", "best evening dress stores",
        "dresses for women", "evening dresses - berlin",
    )
    if any_term(raw_title, EXCLUDED_TERMS_EXTRA) or raw_title.startswith(generic_titles) or any(term in raw_title for term in (
        "dictionary", "translation", "wörterbuch", "übersetzung", "dictionnaire",
        "meaning of ", "how to ", "what is ", "wiktionary", "store directory",
    )):
        return None
    # A search-result snippet alone is not evidence of an actual retailer.
    # Require a retail-related term in the store/profile title itself.
    if not (any(term in raw_title for term in RETAIL_TERMS + OCCASIONWEAR_TERMS)
            or any_term(raw_title, PRODUCT_TERMS+RETAIL_TERMS_EXTRA)
            or query_matches(raw_title,search.query,location_terms)
            or ((known_product or query_product) and search.search_provider != INSTAGRAM_PROVIDER)):
        return None
    is_instagram = canonical.startswith("https://instagram.com/")
    if is_instagram != (search.search_provider == INSTAGRAM_PROVIDER):
        return None
    if is_instagram:
        country, city = verification_scope(search)
        # Candidate only: the profile's own indexed text must indicate retail,
        # occasionwear and the requested city (if any). Never scrape the profile.
        if not any_term(evidence, RETAIL+RETAIL_TERMS_EXTRA):
            return None
        if city and not any(word(evidence, name) for name in (city, *[k for k,v in CITIES.items() if city_matches(v[1],city)])):
            return None
        if not city and country != "OTHER" and not any(word(evidence, name) for name in COUNTRY_NAMES.get(country, ()) if len(name)>3):
            return None
    return canonical, title, snippet, link


def _duplicate(canonical):
    from urllib.parse import urlsplit
    host=(urlsplit(canonical).hostname or "").lower()
    if Prospect.objects.filter(canonical_url=canonical).exists():
        return True
    is_instagram=canonical.startswith("https://instagram.com/")
    if not is_instagram:
        # Some manually added records have another canonical key but the same
        # business website. Compare the normalized website aliases as well.
        aliases = Q()
        for scheme in ("https://", "http://"):
            for prefix in ("", "www."):
                website = scheme + prefix + host
                aliases |= Q(website_url__iexact=website) | Q(website_url__istartswith=website + "/")
        if Prospect.objects.filter(aliases).exists():
            return True
    if is_instagram and instagram_matches(canonical).exists():
        return True
    return False


CONTACT_FIELDS = (("email","email_source_url"),("phone_number","phone_source_url"),
                  ("whatsapp_number","whatsapp_source_url"))


def _store_one(search, item, user, proof=None, new_ids=None):
    info=_precheck(search,item)
    if not info:
        return "skipped"
    canonical,title,snippet,link=info
    is_instagram=canonical.startswith("https://instagram.com/")
    if _duplicate(canonical):
        if is_instagram:
            matched=instagram_matches(canonical).filter(store_verification__kind="website").first()
            if matched:
                GuidedSearchHit.objects.get_or_create(search=search,prospect=matched,defaults={
                    "original_url":link[:500],"original_title":title,"was_new":False})
        return "duplicate"
    country,city=verification_scope(search)
    if is_instagram:
        proof={"kind":"instagram","source_url":link[:500]}
    elif not proof:
        return "skipped"
    else:
        country=proof["country"]
        city=proof["city"]
        if proof.get("instagram") and _duplicate(proof["instagram"]):
            matches=list(instagram_matches(proof["instagram"]).select_for_update()[:2])
            if len(matches)==1:
                existing=matches[0]
                previous=existing.store_verification or {}
                # Enrich an untouched automatic Instagram-only candidate
                # rather than inserting a second company. Preserve its ID,
                # original discovery, name, status and communication history.
                if (previous.get("kind")=="instagram" and not existing.website_url
                        and existing.source=="WEB" and existing.status=="NEW"
                        and not existing.outreach_approved_at and not existing.last_contacted_at
                        and not existing.outreach_emails.exists()):
                    existing.website_url=canonical
                    existing.country=country
                    existing.city=city
                    existing.store_verification={**proof,"instagram_discovery":previous.get("source_url",existing.source_url)}
                    existing.instagram_source_url=proof.get("instagram_source",existing.instagram_source_url)
                    contact_updates=[]
                    for field, source in CONTACT_FIELDS:
                        if proof.get(field) and not getattr(existing,field):
                            setattr(existing,field,proof[field])
                            setattr(existing,source,proof.get(source,""))
                            contact_updates.extend((field,source))
                    if all(getattr(existing,field) for field in ("email","phone_number","whatsapp_number","instagram_url")):
                        existing.contact_scan_at=timezone.now()
                        existing.contact_scan_attempts=max(existing.contact_scan_attempts,1)
                        existing.contact_scan_note="E-posta, Telefon, WhatsApp, Instagram mevcut."
                        contact_updates.extend(("contact_scan_at","contact_scan_attempts","contact_scan_note"))
                    existing.save(update_fields=["website_url","country","city","store_verification","instagram_source_url",*contact_updates])
                    GuidedSearchHit.objects.get_or_create(search=search,prospect=existing,defaults={
                        "original_url":link[:500],"original_title":title,"was_new":False})
            return "duplicate"
    defaults = {
        "name": title,
        "country": country,
        "city": city,
        "website_url": "" if is_instagram else ("https://" + canonical.split("://", 1)[1])[:500],
        "instagram_url": canonical if is_instagram else proof.get("instagram", ""),
        "instagram_source_url": link[:500] if is_instagram else proof.get("instagram_source", ""),
        "source_url": link[:500],
        "source_snippet": snippet,
        "store_verification": proof,
        "source": "WEB",
        "status": "NEW",
        "note": ("Instagram profili Google sonucunda bulundu; mağaza ve adres ayrıca doğrulanmalı." if is_instagram else "Mağaza, abiye/gelinlik ürünleri ve adresi kendi web sitesinden kontrol edildi. Toptan alım isteği henüz bilinmiyor."),
        "message_draft": draft_for(title, country),
        "created_by": user,
    }
    if not is_instagram:
        for field, source in CONTACT_FIELDS:
            if proof.get(field):
                defaults[field]=proof[field]
                defaults[source]=proof.get(source,"")
        if all(defaults.get(field) for field in ("email","phone_number","whatsapp_number","instagram_url")):
            defaults.update(contact_scan_at=timezone.now(),contact_scan_attempts=1,
                            contact_scan_note="E-posta, Telefon, WhatsApp, Instagram bulundu.")
    lead, added = Prospect.objects.get_or_create(
        canonical_url=canonical, defaults=defaults,
    )
    if not added:
        # A lead found 6 months ago (or by a different search) still counts
        # as an old lead. Do NOT put it in the new results table.
        return "duplicate"
    GuidedSearchHit.objects.get_or_create(
        search=search, prospect=lead,
        defaults={
            "original_url": link[:500],
            "original_title": title,
            "was_new": True,
        },
    )
    if new_ids is not None:
        new_ids.append(lead.pk)
    return "new"


def run_next_page(search, user, target_new=PAGE_SIZE):
    """Consume at most one fresh SERP page and return up to target_new NEW shops.

    Never repeat stored candidates, even if the same Google query is recreated
    months later. Unconsumed provider rows stay in pending_results so a click
    that needs 2 fresh shops does not save an extra 18 shops by accident.
    The UI repeats this bounded request to fill a five-new-lead batch.
    """
    key = os.environ.get("SERPER_API_KEY", "").strip()
    if not key:
        raise SearchUnavailable(
            "Google sonuçlarının otomatik aktarımı henüz bağlı değil. "
            "Render'da SERPER_API_KEY tanımlanmalı."
        )
    try:
        target_new = int(target_new)
    except (ValueError, TypeError):
        target_new = PAGE_SIZE
    target_new = min(max(target_new, 1), PAGE_SIZE)
    try:
        return _run_locked_page(search, user, key, target_new)
    except SearchUnavailable as exc:
        GuidedSearch.objects.filter(pk=search.pk).update(last_error=str(exc)[:400])
        raise


def _run_locked_page(search, user, key, target_new):
    """A transaction locks one research cursor; an API call happens at most once."""
    with transaction.atomic():
        locked = GuidedSearch.objects.select_for_update().get(pk=search.pk)
        # Old odd/even cursor pages represented web and Instagram alternately.
        # Convert once under the existing cursor lock, keeping pending rows,
        # history and all prior prospect records intact.
        if locked.search_provider == LEGACY_PROVIDER:
            locked.next_page = locked.next_page // 2 + 1
            locked.search_provider = SEARCH_PROVIDER
            locked.exhausted = locked.next_page > MAX_PAGES
            locked.save(update_fields=["next_page", "search_provider", "exhausted"])
        pending = list(locked.pending_results or [])
        if (locked.exhausted or locked.next_page > MAX_PAGES) and not pending:
            if not locked.exhausted:
                locked.exhausted = True
                locked.save(update_fields=["exhausted"])
            return {
                "status": "EXHAUSTED", "seen": 0, "new": 0,
                "duplicates": 0, "skipped": 0, "page": locked.next_page,
                "pages_fetched": 0, "exhausted": True, "new_ids": [],
            }
        page_number = locked.next_page
        pages_fetched = 0
        if not pending and page_number <= MAX_PAGES:
            scope_country, scope_city = verification_scope(locked)
            rows = _fetch_serper_page(
                key, locked.query + (" Instagram" if locked.search_provider == INSTAGRAM_PROVIDER and not word(locked.query, "Instagram") else ""),
                scope_country, scope_city, page_number,
                **({"search_region":locked.search_region} if locked.search_region else {})
            )
            pages_fetched = 1
            locked.next_page = page_number + 1
            locked.last_page_size = len(rows)
            # Provider objects may contain large snippets. Bound what is
            # retained in the database and never store arbitrary JSON keys.
            pending = [
                {
                    "link": str(item.get("link") or "")[:500],
                    "title": str(item.get("title") or "")[:180],
                    "snippet": str(item.get("snippet") or "")[:1000],
                }
                for item in rows if isinstance(item, dict)
            ]
            # A short page is valid (the free provider may return ten rows).
            # An actually empty organic page completes this ordinary search.
            if not rows:
                locked.exhausted = True
        # Only a bounded number of independent websites per request. Skip
        # obvious mismatches and duplicates before making any network request.
        country,city=verification_scope(locked)
        links=[]
        take=0
        for candidate in pending:
            info=_precheck(locked,candidate)
            if info and locked.search_provider != INSTAGRAM_PROVIDER and not _duplicate(info[0]):
                if info[3] not in links:
                    if len(links)>=SITE_CHECK_LIMIT:
                        break
                    links.append(info[3])
            take += 1
        checked=verify_many(links,country,city,OCCASIONWEAR_TERMS,locked.query) if links else {}
        lock_discovery()
        counts = {"new": 0, "duplicates": 0, "skipped": 0}
        examined = 0
        new_ids = []
        while pending and examined < take and counts["new"] < target_new:
            candidate = pending.pop(0)
            kind = _store_one(locked, candidate, user, checked.get(candidate.get("link")), new_ids)
            counts["duplicates" if kind == "duplicate" else kind] += 1
            examined += 1

        locked.pending_results = pending
        locked.captured_count += examined
        locked.added_count += counts["new"]
        locked.duplicate_count += counts["duplicates"]
        locked.skipped_count += counts["skipped"]
        locked.last_error = ""
        locked.last_import_at = timezone.now()
        if not pending and locked.next_page > MAX_PAGES:
            locked.exhausted = True
        locked.save(update_fields=[
            "pending_results", "captured_count", "added_count",
            "duplicate_count", "skipped_count", "last_page_size",
            "last_error", "last_import_at", "next_page", "exhausted",
        ])
    return {
        "status": "DONE", "seen": examined, "page": page_number,
        "pages_fetched": pages_fetched,
        "exhausted": locked.exhausted and not locked.pending_results,
        "pending": len(locked.pending_results), "new_ids": new_ids, **counts,
    }


def find_or_start(user, country, city, query, mode="WEB", search_region=""):
    """Identical search terms continue their previous page cursor."""
    query = " ".join(query.split())
    city = " ".join(city.split())
    provider=INSTAGRAM_PROVIDER if mode=="INSTAGRAM" else SEARCH_PROVIDER
    providers=(INSTAGRAM_PROVIDER,) if mode=="INSTAGRAM" else (LEGACY_PROVIDER,SEARCH_PROVIDER)
    existing = (
        GuidedSearch.objects.filter(created_by=user, country=country,
                                    city__iexact=city, query__iexact=query, search_region=search_region,
                                    search_provider__in=providers)
        .order_by("-created_at", "-id").first()
    )
    if existing:
        # A search last used several months ago gets a fresh history session
        # (to capture updated Google rankings), while the global Prospect
        # dedupe keeps all older shops from being counted as new.
        last_used = existing.last_import_at or existing.created_at
        if timezone.now() - last_used < timedelta(days=90):
            return existing
    return GuidedSearch.objects.create(
        created_by=user, country=country, city=city, query=query, search_region=search_region,
        google_url="https://www.google.com/search?" + urlencode({"q": (query + (" Instagram" if provider == INSTAGRAM_PROVIDER else "")) if search_region else search_phrase(query + (" Instagram" if provider == INSTAGRAM_PROVIDER else ""), country, city), "num": PAGE_SIZE, **({"gl": "uk" if search_region=="GB" else search_region.lower(), "hl":SEARCH_LANG.get(search_region, REGION_LANGUAGES.get(search_region,"en"))} if search_region else {})}),
        search_provider=provider,
    )
