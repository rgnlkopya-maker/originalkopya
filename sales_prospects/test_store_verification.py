from unittest.mock import patch
import os

from django.contrib.auth.models import Group,User
from django.test import SimpleTestCase,TestCase
from django.urls import reverse

from .automatic_search import OCCASIONWEAR_TERMS, find_or_start, run_next_page, INSTAGRAM_PROVIDER, SEARCH_PROVIDER
from .store_verification import verify_site, effective_scope
from .models import Prospect, GuidedSearch


class PublicStoreVerificationTests(SimpleTestCase):
    def check_site(self, pages, city="Berlin", country="DE", country_block=False, query=""):
        def get(host,ip,path,*args):
            if path=="/robots.txt":
                return (200,"User-agent: *\nDisallow: /\n" if country_block else "User-agent: *\nAllow: /\n","text/plain")
            return (200,pages[path],"text/html") if path in pages else (404,"","")
        with patch("sales_prospects.store_verification.public_address",return_value="93.184.216.34"), patch("sales_prospects.store_verification.safe_get",side_effect=get) as f:
            result=verify_site("https://shop.example-shop.de/",country,city,OCCASIONWEAR_TERMS,query)
        return result,f

    def test_multilingual_indexed_instagram_is_only_a_candidate(self):
        from types import SimpleNamespace
        from .automatic_search import _precheck
        search=SimpleNamespace(country="OTHER",city="",query="Warszawa suknie ślubne",
            search_region="PL",search_provider=INSTAGRAM_PROVIDER)
        self.assertIsNotNone(_precheck(search,{"title":"Salon sukien ślubnych Warszawa",
            "snippet":"Suknie ślubne w naszym salonie","link":"https://instagram.com/warszawa_bridal/"}))
        self.assertIsNone(_precheck(search,{"title":"Salon sukien ślubnych Kraków",
            "snippet":"Suknie ślubne w Krakowie","link":"https://instagram.com/krakow_bridal/"}))

    def test_real_shop_from_address_and_product_page(self):
        result,_=self.check_site({"/":'<h1>Evening dresses and bridal boutique</h1><a href="/impressum">Kontakt</a><a href="https://www.instagram.com/retailshop/">Instagram</a>',"/impressum":"<address>Friedrichstraße 123<br>10117 Berlin<br>Deutschland</address>"})
        self.assertEqual(result["city"],"Berlin")
        self.assertEqual(result["country"],"DE")
        self.assertEqual(result["instagram"],"https://instagram.com/retailshop")
        self.assertEqual(result["address_url"],"https://shop.example-shop.de/impressum")

    def test_immediate_business_contacts_from_same_verified_pages(self):
        pages={"/":'<h1>Evening dress boutique</h1><address>Friedrichstraße 123 10117 Berlin</address><a href="/kontakt">Kontakt</a>',
               "/kontakt":'<a href="tel:+49301234567">Telefon</a><a href="mailto:shop@example-shop.de">E-Mail</a><a href="https://wa.me/49301234567">WhatsApp</a><a href="https://instagram.com/verified_shop/">Instagram</a>'}
        proof,_=self.check_site(pages)
        self.assertEqual(proof["phone_number"],"+49301234567")
        self.assertEqual(proof["whatsapp_number"],"49301234567")
        self.assertEqual(proof["email"],"shop@example-shop.de")
        self.assertEqual(proof["instagram"],"https://instagram.com/verified_shop")
        self.assertEqual(proof["phone_source_url"],"https://shop.example-shop.de/kontakt")

    def test_russian_store_with_local_address_and_product(self):
        html='<h1>Салон вечерние платья</h1><script type="application/ld+json">{"@type":"ClothingStore","address":{"@type":"PostalAddress","streetAddress":"Тверская улица 12","postalCode":"125009","addressLocality":"Москва","addressCountry":"RU"}}</script>'
        proof,_=self.check_site({"/":html},city="Москва",country="RU")
        self.assertEqual(proof["country"],"RU")
        self.assertEqual(proof["city"],"Москва")

    def test_local_languages_not_a_google_keyword_whitelist(self):
        import json
        cases = [
            ("PL", "Warszawa", "Salon sukien wieczorowych", "Suknie wieczorowe", "Kontakt"),
            ("RO", "București", "Magazin rochii de seară", "Rochii de seară", "Contacte"),
            ("GR", "Αθήνα", "Κατάστημα βραδινά φορέματα", "Βραδινά φορέματα", "Επικοινωνία"),
            ("JP", "東京", "ウェディングドレス専門店", "ウェディングドレス", "お問い合わせ"),
            ("CN", "上海", "晚礼服专卖店", "晚礼服", "联系我们"),
            ("SA", "الرياض", "متجر فساتين سهرة", "فساتين سهرة", "اتصل"),
            ("TH", "กรุงเทพ", "ร้านชุดราตรี", "ชุดราตรี", "ติดต่อ"),
        ]
        for cc, city, heading, category, contact in cases:
            with self.subTest(cc=cc):
                # The original query can be Turkish; website proof is local.
                address=json.dumps({"@type":"ClothingStore","address":{
                    "@type":"PostalAddress", "streetAddress":"Street 12",
                    "addressLocality":city,"addressCountry":cc,"postalCode":"12345"}})
                result, get=self.check_site({"/":f'<h1>{heading}</h1><p>{category}</p><a href="/info">{contact}</a>',
                    "/info":f'<script type="application/ld+json">{address}</script><a href="tel:+48123456789">Tel</a>'},
                    country=cc,city=city,query="abiye mağazası")
                self.assertIsNotNone(result)
                self.assertEqual(result["country"],cc)
                self.assertEqual(result["address_url"],"https://shop.example-shop.de/info")

    def test_unknown_language_uses_user_query_only_with_structured_store_and_product(self):
        import json
        address={"@type":"PostalAddress","streetAddress":"Street 12","postalCode":"12345",
                 "addressLocality":"Nairobi","addressCountry":"KE"}
        def html(store="ClothingStore", product="Mavazi ya harusi", country="KE"):
            data=[{"@type":store,"address":{**address,"addressCountry":country}},
                  {"@type":"Product","name":product}]
            return '<h1>Mavazi ya harusi</h1><script type="application/ld+json">'+json.dumps(data)+'</script>'
        result,_=self.check_site({"/":html()},country="KE",city="",query="Nairobi mavazi ya harusi")
        self.assertIsNotNone(result)
        for wrong in (html(store="Organization"),html(product="Shoes"),html(country="TZ")):
            result,_=self.check_site({"/":wrong},country="KE",city="",query="Nairobi mavazi ya harusi")
            self.assertIsNone(result)

    def test_local_directory_and_online_only_still_rejected(self):
        for text in ("Katalog firm", "Tylko online"):
            result,_=self.check_site({"/":f'<h1>Salon suknie ślubne</h1><p>{text}</p><address>ulica Długa 12 00-001 Warszawa Polska</address>'},country="PL",city="Warszawa",query="suknie ślubne")
            self.assertIsNone(result)

    def test_wrong_city_mention_is_not_address(self):
        result,_=self.check_site({"/":"<h1>Bridal and evening dresses boutique</h1>We ship to Berlin.<a href='/contact'>Contact</a>","/contact":"<address>Fasanenstraße 5<br>47051 Duisburg</address>"})
        self.assertIsNone(result)

    def test_alteration_only_without_products_rejected(self):
        result,_=self.check_site({"/":"<h1>Schneiderei</h1><address>Friedrichstraße 10 10117 Berlin</address><p>Alterations only</p>"})
        self.assertIsNone(result)

    def test_structured_store_address(self):
        html='''<h1>Abendkleider</h1><script type="application/ld+json">{"@type":"ClothingStore","address":{"@type":"PostalAddress","streetAddress":"Kurfürstendamm 10","postalCode":"10719","addressLocality":"Berlin","addressCountry":"DE"}}</script>'''
        result,_=self.check_site({"/":html})
        self.assertEqual(result["city"],"Berlin")
        result,_=self.check_site({"/":html},city="Hamburg")
        self.assertIsNone(result)

    def test_robots_and_unreachable_are_not_verified(self):
        result,get=self.check_site({"/":"<h1>Bridal boutique</h1>"},country_block=True)
        self.assertIsNone(result)
        self.assertEqual(get.call_count,1)
        result,_=self.check_site({})
        self.assertIsNone(result)

    def test_known_city_in_free_text(self):
        self.assertEqual(effective_scope("OTHER","","berlin evening dress"),("DE","Berlin"))
        self.assertEqual(effective_scope("OTHER","","evening dress"),("OTHER",""))
        self.assertEqual(effective_scope("OTHER","","Germany bridal boutique"),("DE",""))


class SearchModeTests(TestCase):
    def setUp(self):
        user=User.objects.create_user("research-patron")
        user.groups.add(Group.objects.get_or_create(name="patron")[0])
        self.user=user
        self.client.force_login(user)

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search._fetch_serper_page")
    @patch("sales_prospects.store_verification.public_address",return_value="93.184.216.34")
    @patch("sales_prospects.store_verification.safe_get")
    def test_polish_search_user_entrypoint_and_real_verification(self, get, ip, fetch):
        fetch.return_value=[
            {"title":"Salon sukien wieczorowych Warszawa","link":"https://salon.example.pl/","snippet":"Suknie ślubne"},
            {"title":"Suknie ślubne Warszawa katalog firm","link":"https://directory.example.pl/"},
        ]
        def pages(host,ip,path,*args):
            if path=="/robots.txt":
                return 404,"",""
            if host=="directory.example.pl":
                return 200,"<h1>Katalog firm, suknie ślubne Warszawa</h1>","text/html"
            return 200, '<h1>Salon sukien wieczorowych</h1><p>Suknie wieczorowe</p><address>ulica Długa 12 00-001 Warszawa Polska</address><a href="tel:+48123456789">Telefon</a>',"text/html"
        get.side_effect=pages
        r=self.client.post(reverse("prospect_automatic_batch"),{
            "query":"Warszawa suknie wieczorowe","mode":"WEB","search_region":"PL"},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",secure=True)
        self.assertEqual(r.status_code,200,r.content)
        self.assertEqual(r.json()["new"],1,r.json())
        self.assertEqual(Prospect.objects.get().city,"Warszawa")
        self.assertEqual(Prospect.objects.get().phone_number,"+48123456789")
        fetch.assert_called_once_with("dummy","Warszawa suknie wieczorowe","PL","Warszawa",1,search_region="PL")

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search.urlopen")
    def test_region_selector_changes_provider_origin_and_history_not_words(self, fetch):
        import io,json
        page=self.client.get(reverse("prospect_list"),secure=True)
        self.assertContains(page,'id="xt-region"')
        self.assertContains(page,'Rusya')
        self.assertContains(page,'Türkiye')
        self.assertNotContains(page,'id="xt-city"')
        payloads=[]
        def respond(request, timeout):
            payloads.append(json.loads(request.data))
            return io.BytesIO(b'{"organic":[]}')
        fetch.side_effect=respond
        query="Berlin abiye firmaları"
        for region in ("DE","TR","RU","DE"):
            result=self.client.post(reverse("prospect_automatic_batch"),
                {"query":query,"mode":"WEB","search_region":region},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",secure=True)
            self.assertEqual(result.status_code,200,result.content)
        self.assertEqual([p["q"] for p in payloads],[query]*3)
        self.assertEqual([p["gl"] for p in payloads],["de","tr","ru"])
        self.assertEqual(GuidedSearch.objects.count(),3)
        self.assertEqual(set(GuidedSearch.objects.values_list("search_region",flat=True)),{"DE","TR","RU"})

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search._fetch_serper_page", return_value=[])
    def test_query_only_form_sends_inferred_location_for_both_modes(self, fetch):
        page=self.client.get(reverse("prospect_list"),secure=True)
        self.assertNotContains(page, 'id="xt-country"')
        self.assertNotContains(page, 'id="xt-city"')
        self.assertContains(page, 'id="xt-mode"')
        self.assertContains(page, 'id="xt-query"')
        for mode in ("WEB","INSTAGRAM"):
            result=self.client.post(reverse("prospect_automatic_batch"),
                {"query":"Berlin Abendkleider","mode":mode},
                HTTP_X_REQUESTED_WITH="XMLHttpRequest",secure=True)
            self.assertEqual(result.status_code,200,result.content)
        fetch.assert_any_call("dummy","Berlin Abendkleider","DE","Berlin",1)
        fetch.assert_any_call("dummy","Berlin Abendkleider Instagram","DE","Berlin",1)
        self.assertEqual(GuidedSearch.objects.count(),2)

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search._fetch_serper_page")
    @patch("sales_prospects.automatic_search.verify_many")
    def test_real_entrypoint_mode_source_and_cross_mode_dedupe(self, verify, fetch):
        website={"title":"Berlin evening dresses boutique", "link":"https://berlin-store.example.com/"}
        instagram={"title":"Berlin bridal boutique", "link":"https://instagram.com/berlin_store/","snippet":"Evening gowns and dress boutique Berlin"}
        ig2={"title":"Berlin bridal boutique", "link":"https://instagram.com/second_store/","snippet":"Evening gowns and dress boutique Berlin"}
        wrong={"title":"Vienna evening dress boutique","link":"https://instagram.com/vienna_shop/","snippet":"Bridal store in Vienna"}
        fetch.side_effect=[[website,instagram],[instagram,ig2,wrong]]
        verify.return_value={website["link"]:{"kind":"website","country":"DE","city":"Berlin","address":"10117 Berlin","address_url":website["link"],"retail_url":website["link"],"product_url":website["link"],"instagram":"https://instagram.com/berlin_store","instagram_source":website["link"],"phone_number":"+49301234567","phone_source_url":website["link"],"email":"shop@example.com","email_source_url":website["link"],"whatsapp_number":"49301234567","whatsapp_source_url":website["link"]}}
        url=reverse("prospect_automatic_batch")
        params={"country":"DE","city":"Berlin","query":"evening dress boutique"}
        r=self.client.post(url,{**params,"mode":"WEB"},HTTP_X_REQUESTED_WITH="XMLHttpRequest",secure=True)
        self.assertEqual(r.status_code,200,r.content)
        self.assertEqual(r.json()["new"],1)
        lead=Prospect.objects.get(pk=r.json()["new_ids"][0])
        self.assertEqual(lead.phone_number,"+49301234567")
        self.assertEqual(lead.email,"shop@example.com")
        self.assertEqual(lead.whatsapp_number,"49301234567")
        self.assertFalse(lead.email_checked)
        page=self.client.get(reverse("prospect_list"),{"scope":"search","history_id":r.json()["search_id"],"batch_ids":str(lead.pk)},secure=True)
        self.assertContains(page,"+49301234567")
        self.assertContains(page,"shop@example.com")
        self.assertContains(page,"wa.me/49301234567")
        r=self.client.post(url,{**params,"mode":"INSTAGRAM"},HTTP_X_REQUESTED_WITH="XMLHttpRequest",secure=True)
        self.assertEqual(r.status_code,200,r.content)
        self.assertEqual((r.json()["new"],r.json()["duplicates"],r.json()["skipped"]),(1,1,1))
        self.assertEqual(GuidedSearch.objects.count(),2)
        self.assertEqual(Prospect.objects.count(),2)
        self.assertEqual(Prospect.objects.get(instagram_url="https://instagram.com/second_store").store_verification["kind"],"instagram")
        fetch.assert_any_call("dummy","evening dress boutique Instagram","DE","Berlin",1)
        self.assertEqual(verify.call_count,1)
        page=self.client.get(reverse("prospect_list"),{"verification":"instagram"},secure=True)
        self.assertContains(page,"Instagram adayı · doğrulanmadı")
        self.assertNotContains(page,"Adres ve mağaza kaynağı")
        self.assertContains(page,"Google Mağaza Araması")

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search._fetch_serper_page")
    @patch("sales_prospects.automatic_search.verify_many")
    def test_page_budget_preserves_pending_and_unverified_is_not_saved(self, verify, fetch):
        fetch.return_value=[{"title":f"Evening dress boutique {i}","link":f"https://shop{i}.example.com"} for i in range(13)]
        verify.return_value={}
        search=find_or_start(self.user,"DE","Berlin","evening dress")
        a=run_next_page(search,self.user)
        self.assertEqual((a["seen"],a["new"],a["pending"]),(6,0,7))
        b=run_next_page(search,self.user)
        self.assertEqual((b["seen"],b["pending"],b["pages_fetched"]),(6,1,0))
        c=run_next_page(search,self.user)
        self.assertEqual((c["seen"],c["pending"]),(1,0))
        self.assertEqual(fetch.call_count,1)
        self.assertEqual(Prospect.objects.count(),0)

    @patch.dict(os.environ, {"SERPER_API_KEY":"dummy"})
    @patch("sales_prospects.automatic_search._fetch_serper_page")
    @patch("sales_prospects.automatic_search.verify_many")
    def test_instagram_first_promotes_existing_exact_profile(self, verify, fetch):
        ig={"title":"Indigo Pearl Berlin bridal boutique","link":"https://www.instagram.com/IndigoPearlBerlin/","snippet":"Berlin evening dress boutique"}
        web={"title":"Indigo Pearl Abendkleider Berlin","link":"https://indigo-pearl.eu/"}
        fetch.side_effect=[[ig],[web]]
        verify.return_value={web["link"]:{"kind":"website","country":"DE","city":"Berlin","address":"Berlin, Germany","address_url":"https://indigo-pearl.eu/impressum/","product_url":web["link"],"retail_url":web["link"],"instagram":"https://instagram.com/indigopearlberlin","instagram_source":"https://indigo-pearl.eu/tipps-fuer-das-perfekte-abiballkleid/"}}
        igsearch=find_or_start(self.user,"DE","Berlin","evening dress boutique","INSTAGRAM")
        self.assertEqual(run_next_page(igsearch,self.user)["new"],1)
        id=Prospect.objects.get().pk
        websearch=find_or_start(self.user,"DE","Berlin","evening dress boutique","WEB")
        result=run_next_page(websearch,self.user)
        self.assertEqual((result["new"],result["duplicates"]),(0,1))
        row=Prospect.objects.get()
        self.assertEqual(row.pk,id)
        self.assertEqual(row.website_url,"https://indigo-pearl.eu")
        self.assertEqual(row.store_verification["kind"],"website")
        self.assertEqual(row.store_verification["instagram_discovery"],ig["link"])
        self.assertEqual(websearch.hits.get().was_new,False)
        self.assertEqual(igsearch.hits.get().prospect_id,id)

    def test_late_first_party_link_preserves_records_and_active_count(self):
        from sales_prospects.contact_enrichment import enrich_prospect_contact
        web=Prospect.objects.create(name="Indigo Pearl",country="DE",city="Berlin",canonical_url="https://indigo-pearl.eu",website_url="https://indigo-pearl.eu",store_verification={"kind":"website"})
        ig=Prospect.objects.create(name="Indigo Pearl Berlin",country="DE",city="Berlin",source="WEB",canonical_url="https://instagram.com/indigopearlberlin",instagram_url="https://www.instagram.com/indigopearlberlin/",store_verification={"kind":"instagram","source_url":"https://www.instagram.com/indigopearlberlin/"})
        other=Prospect.objects.create(name="Indigo Pearl Berlin",country="DE",canonical_url="https://instagram.com/different_handle",instagram_url="https://instagram.com/different_handle",source="WEB",store_verification={"kind":"instagram"})
        with patch("sales_prospects.contact_enrichment.extract_public_business_contacts",return_value={"instagram_url":"https://instagram.com/indigopearlberlin","instagram_source_url":"https://indigo-pearl.eu/tipps-fuer-das-perfekte-abiballkleid/"}):
            self.assertEqual(enrich_prospect_contact(web),1)
        ig.refresh_from_db();other.refresh_from_db()
        self.assertEqual(ig.store_verification["kind"],"instagram_linked")
        self.assertEqual(ig.store_verification["linked_prospect_id"],web.pk)
        self.assertEqual(other.store_verification["kind"],"instagram")
        self.assertEqual(Prospect.objects.count(),3)
        active=self.client.get(reverse("prospect_list"),secure=True)
        self.assertEqual(active.context["counts"]["all"],2)
        self.assertEqual(active.context["page"].paginator.count,2)
        linked=self.client.get(reverse("prospect_list"),{"verification":"instagram_linked"},secure=True)
        self.assertContains(linked,"Mevcut mağazayla eşleşti")
