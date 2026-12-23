"""Unicode-aware business relevance, without translating or changing Google queries.

Known occasionwear synonyms help when the search and the site's languages
differ. Unlisted languages can use the actual search phrase as a product
signal, but only with a first-party structured clothing-store/product record.
Search snippets never prove a store or its address.
"""
import re
import unicodedata
from functools import lru_cache

# Product/category phrases rather than generic words such as fashion or clothes.
# Inflected forms are included where common; these are not a language whitelist.
PRODUCT_TERMS = (
    # English, Turkish, German, Dutch, French, Italian, Spanish, Portuguese
    "evening dresses", "evening gowns", "wedding dresses", "wedding gowns",
    "occasion dresses", "formal dresses", "prom dresses", "ball gowns", "bridal gowns",
    "abiye elbise", "abiye elbiseler", "gelinlikler", "nişanlık", "nişan elbisesi",
    "abendkleider", "brautkleider", "brautmoden", "cocktailkleider", "festkleider",
    "abiballkleider", "ballkleider", "abendkleidung", "galakleider", "avondjurken",
    "trouwjurken", "trouwjurk", "galajurken", "feestjurken", "bruidsjurken", "bruidsjurk",
    "robes de soirée", "robes de mariée", "robes de mariage", "robes de cérémonie",
    "abiti da sera", "abito da sera", "abiti da sposa", "vestiti da cerimonia",
    "vestido de noche", "vestidos de noche", "vestidos de fiesta", "vestidos de novia",
    "vestidos de cerimónia", "vestidos de cerimônia", "vestido de festa", "vestidos de festa",
    "vestidos de noiva", "vestido de noiva", "vestidos de gala",
    # Polish, Czech, Slovak, Hungarian, Romanian
    "suknia wieczorowa", "suknie wieczorowe", "sukienki wieczorowe", "sukienka wieczorowa",
    "suknie ślubne", "suknia ślubna", "sukien ślubnych", "sukien wieczorowych", "suknie balowe", "sukienki koktajlowe",
    "večerní šaty", "společenské šaty", "svatební šaty", "plesové šaty",
    "večerné šaty", "spoločenské šaty", "svadobné šaty",
    "estélyi ruha", "estélyi ruhák", "alkalmi ruha", "alkalmi ruhák", "menyasszonyi ruha",
    "menyasszonyi ruhák", "rochii de seară", "rochie de seară", "rochii de ocazie",
    "rochii de mireasă", "rochie de mireasă", "rochii de gală",
    # Greek, Balkan, Baltic, Nordic
    "βραδινά φορέματα", "βραδινό φόρεμα", "νυφικά", "νυφικό", "φορέματα για γάμο",
    "večernje haljine", "večernja haljina", "svečane haljine", "vjenčanice", "venčanice",
    "вечерни рокли", "официални рокли", "булчински рокли", "вечерње хаљине", "венчанице",
    "вечерни фустани", "венчаници", "fustane mbrëmjeje", "fustane nusërie",
    "vakarinės suknelės", "vestuvinės suknelės", "vakarkleitas", "kāzu kleitas",
    "õhtukleidid", "pulmakleidid", "aftonklänningar", "festklänningar", "brudklänningar",
    "aftenkjoler", "festkjoler", "brudekjoler", "selskapskjoler", "kveldskjoler",
    "iltapuvut", "iltapuku", "juhlamekot", "hääpuvut", "häämekot",
    # Slavic, Caucasus, Central Asia
    "вечерние наряды", "вечерних платьев", "свадебных платьев", "випускні сукні",
    "вечірні сукні", "вечірня сукня", "весільні сукні", "весільна сукня",
    "вячэрнія сукенкі", "вясельныя сукенкі", "кешкі көйлектер", "үйлену көйлектері",
    "kechki liboslar", "to‘y liboslari", "ziyafət donları", "gəlinlik",
    "საღამოს კაბები", "საქორწილო კაბები", "երեկոյան զգեստներ", "հարսանեկան զգեստներ",
    # Arabic, Persian, Hebrew
    "فساتين سهرة", "فساتين السهرة", "فستان سهرة", "فساتين زفاف", "فساتين الزفاف",
    "فساتين مناسبات", "فساتين خطوبة", "لباس مجلسی", "لباس شب", "لباس عروس", "پیراهن مجلسی",
    "שמלות ערב", "שמלת ערב", "שמלות כלה", "שמלת כלה",
    # East/South/Southeast Asia
    "晚礼服", "晚禮服", "婚纱", "婚紗", "礼服裙", "禮服裙", "新娘礼服",
    "イブニングドレス", "ウェディングドレス", "ウエディングドレス", "パーティードレス",
    "이브닝드레스", "이브닝 드레스", "웨딩드레스", "웨딩 드레스", "파티드레스",
    "ชุดราตรี", "ชุดแต่งงาน", "ชุดเจ้าสาว", "ชุดออกงาน", "đầm dạ hội", "váy dạ hội",
    "váy cưới", "đầm dự tiệc", "gaun malam", "gaun pengantin", "baju pengantin",
    "gaun pesta", "baju pesta", "pakaian pengantin", "baju nikah",
    "शाम की पोशाक", "दुल्हन की पोशाक", "शादी का गाउन", "ईवनिंग गाउन",
    "বিয়ের পোশাক", "সান্ধ্য গাউন", "شادی کا جوڑا", "شام کا لباس",
    "gelin köýnegi", "gaun kasal", "aandrokke", "trourokke",
)

RETAIL_TERMS_EXTRA = (
    "shop", "boutiques", "shops", "stores", "geschäft", "geschäfte", "fachgeschäft",
    "boutiques", "magasins", "boutique de mariage", "loja", "lojas", "atelier de noivas",
    "sklep", "sklepy", "salon sukien", "salon ślubny", "butik", "butiki",
    "obchod", "prodejna", "svatební salon", "predajňa", "svadobný salón",
    "üzlet", "ruhaszalon", "szalon", "magazin", "magazine", "salon de mirese",
    "κατάστημα", "μπουτίκ", "νυφικό κατάστημα", "prodavnica", "trgovina", "butik",
    "салон", "магазин", "бутик", "магазини", "магазин за рокли", "салони",
    "parduotuvė", "veikals", "kauplus", "butik", "butikker", "butiker", "liike", "myymälä",
    "متجر", "محل", "بوتيك", "معرض", "فروشگاه", "مزون", "بوتیک", "חנות", "בוטיק",
    "专卖店", "專賣店", "门店", "門店", "婚纱店", "婚紗店", "ร้าน", "สตูดิโอ",
    "ショップ", "店舗", "専門店", "ブティック", "매장", "전문점", "부티크",
    "cửa hàng", "cua hang", "shop", "toko", "kedai", "بوتیک", "दुकान", "स्टोर",
    "দোকান", "শোরুম", "دکان", "магазини", "крамниця", "салон суконь",
    "дүкен", "do‘kon", "mağaza", "მაღაზია", "խանութ",
)

CONTACT_TERMS_EXTRA = (
    "kontakty", "kontaktujte", "kontakti", "kapcsolat", "elérhetőség", "contacte", "contato",
    "iletişim", "iletisim", "адрес", "контакты", "контакти", "επικοινωνία", "διεύθυνση",
    "связаться", "kontaktai", "kontakti", "yhteystiedot", "osoite", "kontakt oss",
    "联系我们", "聯絡我們", "联系方式", "聯繫", "アクセス", "お問い合わせ", "店舗情報",
    "문의", "오시는 길", "연락처", "ติดต่อ", "ที่อยู่", "liên hệ", "dia chi",
    "hubungi", "kontak", "اتصل", "تواصل", "العنوان", "تماس", "כתובת", "צור קשר",
)

NO_SPACE_SCRIPT = re.compile(r"[\u0e00-\u0e7f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]")
EXCLUDED_TERMS_EXTRA = (
    "sólo online", "solo online", "uniquement en ligne", "tylko online", "pouze online",
    "только онлайн", "только интернет-магазин", "רק באינטרנט", "网上销售",
    "仅在线", "ネット通販のみ", "온라인 전용", "فقط اونلاين", "فقط آنلاین", "directory",
    "katalog firm", "каталог компаний", "annuaire des entreprises", "directory of stores",
)


def normalize(value):
    value = unicodedata.normalize("NFKD", str(value or "").casefold())
    return "".join(c for c in value if not unicodedata.combining(c)).replace("ł","l").replace("ı","i").replace("’","'").replace("‘","'")


@lru_cache(maxsize=4096)
def _pattern(term):
    term = normalize(term)
    # CJK/Thai often contain no spaces between words.
    if NO_SPACE_SCRIPT.search(term):
        return re.compile(re.escape(term))
    return re.compile(r"(?<!\w)" + re.escape(term) + r"(?!\w)")


def any_term(text, terms):
    text = normalize(text)
    return any(_pattern(term).search(text) for term in terms if term)


def query_tokens(query, locations=()):
    """Keep only meaningful user wording; remove known places and shop words."""
    value = normalize(query)
    ignore = set()
    for phrase in (*locations, *RETAIL_TERMS_EXTRA, "instagram", "store", "mağaza", "firmaları", "firması",
                   "şirket", "şirketleri", "near me", "near", "online", "best", "shop", "boutique", "the", "and", "for"):
        ignore.update(re.findall(r"[^\W\d_]+", normalize(phrase)))
    return tuple(dict.fromkeys(t for t in re.findall(r"[^\W\d_]+", value)
                               if t not in ignore and (len(t)>=3 or NO_SPACE_SCRIPT.search(t))))


def query_matches(text, query, locations=()):
    """Unknown-language fallback. Require a distinctive match, not a city."""
    tokens = query_tokens(query, locations)
    if not tokens:
        return False
    if len(tokens) == 1 and len(tokens[0]) < 7 and not NO_SPACE_SCRIPT.search(tokens[0]):
        return False
    # Exact normalized matches; no fuzzy similarity or automatic translation.
    return all(any_term(text, (token,)) for token in tokens)


def schema_type(node, names):
    typ = node.get("@type", ())
    if not isinstance(typ, (tuple, list)):
        typ = (typ,)
    return any(str(t).rsplit("/", 1)[-1] in names for t in typ)


def structured_query_product(page, query, locations=()):
    for node in page.nodes():
        if schema_type(node, ("Product","ProductGroup")):
            fields = " ".join(v for k in ("name","category","description") if isinstance((v:=node.get(k)),str))
            if query_matches(fields, query, locations):
                return True
    return False
