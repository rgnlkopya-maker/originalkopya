"""Resolve only an explicitly matching business Instagram handle.
Never merge on a similar name or delete existing prospects."""
from django.db.models import Q
from django.db import transaction, connection
from .research import canonical_url
from .models import Prospect


def instagram_matches(value):
    key=canonical_url(value or "")
    if not key.startswith("https://instagram.com/"):
        return Prospect.objects.none()
    handle=key.rsplit("/",1)[-1]
    aliases=Q(canonical_url=key)
    for scheme in ("https","http"):
        for host in ("instagram.com","www.instagram.com","m.instagram.com"):
            url=f"{scheme}://{host}/{handle}"
            aliases |= Q(instagram_url__iexact=url)|Q(instagram_url__iexact=url+"/")
    return Prospect.objects.filter(aliases)


def lock_discovery():
    # One short, serialized identity-writing stage for simultaneous searches.
    # Public network checks have already completed, before taking this lock.
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)",[917230126])


@transaction.atomic
def flag_linked_instagram_candidate(web_lead, handle, source):
    """When late first-party evidence connects two rows, preserve both IDs,
    histories and user records. Only a fresh, unsent automatic candidate
    may be linked out of the active prospect count.
    """
    if not web_lead.website_url or not handle or not source:
        return
    lock_discovery()
    current=Prospect.objects.select_for_update().filter(pk=web_lead.pk).first()
    if not current or current.website_url != web_lead.website_url or canonical_url(current.instagram_url)!=canonical_url(handle):
        return
    if instagram_matches(handle).exclude(pk=current.pk).exclude(website_url="").exists():
        return  # Ambiguous first-party match; retain all records for review.
    candidates=instagram_matches(handle).exclude(pk=current.pk).select_for_update()
    for candidate in candidates:
        proof=candidate.store_verification or {}
        if (proof.get("kind")=="instagram" and not candidate.website_url and
                candidate.source=="WEB" and candidate.status=="NEW" and
                not candidate.outreach_approved_at and not candidate.last_contacted_at and
                not candidate.outreach_emails.exists()):
            candidate.store_verification={**proof, "kind":"instagram_linked",
                "linked_prospect_id":current.pk,"link_source":source}
            candidate.save(update_fields=["store_verification"])
