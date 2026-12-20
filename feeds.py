"""
Fuentes públicas que el vigilante junta en feed.json para que la app las lea
sin ninguna clave:
  - Ofertas de Nintendo Switch / Switch 2 de todas las tiendas (RSS de Slickdeals)
  - Noticias oficiales de Nintendo (canal de YouTube de Nintendo of America)
"""
import datetime
import email.utils
import hashlib
import json
import html
import re
import time
import xml.etree.ElementTree as ET
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import requests

HEADERS = {"User-Agent": "NinStockWatcher/1.0 (+https://github.com)"}

DEAL_FEEDS = [
    "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1",
    "https://slickdeals.net/newsearch.php?mode=popdeals&searcharea=deals&searchin=first&rss=1",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=nintendo+switch",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=switch+2",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=nintendo",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=amiibo",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=pokemon",
    "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1&q=pokemon",
    "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1&q=nintendo",
    "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1&q=switch",
    # Ediciones de coleccionista y consolas de edición limitada (se agregan solas a Colección)
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=limited+edition",
    "https://slickdeals.net/newsearch.php?searchin=first&forumchoice%5B%5D=9&rss=1&q=collector%27s+edition",
]
# Solo fuentes oficiales de Nintendo
# (fuente, url, idioma). Solo canales oficiales de Nintendo; la app traduce al otro idioma.
NEWS_FEEDS = [
    ("Nintendo", "https://www.youtube.com/feeds/videos.xml?channel_id=UCGIY_O-8vW4rfX98KlMkvRg", "en"),
    ("Pokémon", "https://www.youtube.com/feeds/videos.xml?channel_id=UCFctpiB_Hnlk3ejWfHqSm6Q", "en"),
]
# Videos que no son noticias: episodios y clips del anime, versiones de otros países
YT_SKIP = re.compile(r"^\[(UK|AU|CA|EU)\]|pok[eé]mon the series|full episode|pok[eé]mon kids|pok[eé]mon horizons|"
                     r"for \d+ minutes|\| seasons? \d|official clip|compilation|asmr|lofi|\d+-hour|mix to relax|\bmusic\b", re.I)
YT_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/130.0 Safari/537.36", "Accept-Language": "en-US,en;q=0.9"}
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
YT = "{http://www.youtube.com/xml/schemas/2015}"
# Noticias de Nintendo ya escritas por Al Día RD, en español y en inglés
ALDIA_JSON = "https://aldiard.com/noticias.json"
ALDIA_BASE = "https://aldiard.com"
ALDIA_NINTENDO = re.compile(r"nintendo|switch|zelda|mario|pok[eé]mon|kirby|metroid|donkey kong|splatoon|"
                            r"animal crossing|xenoblade|fire emblem|pikmin|amiibo|smash bros|eshop", re.I)

KEEP_DAYS = 14   # las ofertas se quedan 2 semanas (si se agotan, la app pasa a la siguiente tienda)
START = time.monotonic()
LINKS_BUDGET_S = 300      # máximo 5 min por corrida buscando links de ofertas
DEKU_BUDGET_S = 150       # máximo 2,5 min por corrida abriendo páginas de juegos
DEBUG_DIR = None  # carpeta para copias de páginas (la pone watcher.py)
MAX_DEALS = 150
MAX_NEWS = 30

IS_SWITCH = re.compile(r"nintendo switch|switch\s*2\b|\(switch\)|\bfor switch\b|[-–]\s*switch\b|\bNSW\b", re.I)
IS_DIGITAL = re.compile(r"\beshop\b|\bdigital\b|\bdownload\b|gift card|switch online|\be-?code\b", re.I)
IS_AMIIBO = re.compile(r"\bamiibo\b", re.I)
IS_POKEMON = re.compile(r"pok[eé]mon", re.I)
# Reacondicionado / caja abierta / usado: el precio no es el del producto nuevo que la gente ve en la tienda
IS_REFURB = re.compile(r"refurb|renewed|open[- ]box|pre-?owned|\bused\b|good condition|fair condition|"
                       r"excellent condition|certified restored|seller refurbished", re.I)
# Cosas de otras consolas (ej. "Xbox Series S ... and Nintendo Switch", capturadoras "for PC, Switch 2, PS5")
IS_OTHER_PLATFORM = re.compile(r"\bxbox\b|\bseries [sx]\b|playstation|\bps[45]\b|steam deck|meta quest|"
                               r"\brog ally\b|legion go|\biphone\b|\bipad\b|\bandroid\b", re.I)
# Tiendas poco fiables o de "solo en la app" que no queremos mostrar
BAD_STORE = re.compile(r"tiktok|aliexpress|temu|shein|\bwish\b|dhgate|ebay", re.I)


def not_for_app(d):
    """True si la oferta no debe salir: otra consola, tienda poco fiable."""
    t = d.get("title", "")
    return bool(IS_OTHER_PLATFORM.search(t) or re.search(r"tiktok shop|aliexpress|\bapp only\b", t, re.I)
                or BAD_STORE.search(d.get("store", "")) or BAD_STORE.search(d.get("store_url") or ""))


IS_NINTENDO_WORD = re.compile(r"nintendo|joy-?con|amiibo|\bnsw\b", re.I)
# Productos de Pokémon que no son juegos: cartas (TCG), peluches, figuras
IS_POKEMON_MERCH = re.compile(r"\btcg\b|trading card|elite trainer|booster|premium collection|collection box|\bbinder\b|"
                              r"plush|squishmallow|figure|\blego\b|mega construx|\btins?\b|\bcards?\b|\bdeck\b", re.I)
IS_NOT_POKEMON_DEAL = re.compile(r"\bpokemon go\b|pok[eé]mon go\b|\bcoins?\b|\bpokecoins?\b|t-?shirt|hoodie|pajama|sock", re.I)
IS_COLLECTOR = re.compile(r"collector'?s?|limited edition|special edition|anniversary edition|premium edition|"
                          r"steelbook|\bamiibo\b|signature edition|launch edition|"
                          r"elite trainer box|ultra[- ]premium collection", re.I)
IS_HARDWARE = re.compile(r"console|bundle|controller|joy-?con|amiibo|\bcase\b|\bdock\b|headset|microsd|charging|grip", re.I)
STORES = ["Best Buy", "GameStop", "Walmart", "Target", "Amazon", "Nintendo", "Costco", "Sam's Club",
          "Woot", "eBay", "Kohl's", "Newegg", "Meijer", "Macy's", "BJ's", "Dell", "Lowe's", "Home Depot"]
PRICE_RE = re.compile(r"\$\s?([\d,]+(?:\.\d{1,2})?)")
IMG_RE = re.compile(r"(https?://[^\s\"'<>]+?\.(?:jpe?g|png|webp|gif|thumb)(?:\?[^\s\"'<>]*)?)", re.I)
IMG_TAG_RE = re.compile(r"<img[^>]+src=[\"'](https?://[^\"']+)[\"']", re.I)
MEDIA_RE = re.compile(r"(?:url|href)=[\"'](https?://[^\"']+)[\"'][^>]*(?:image|medium=[\"']image)", re.I)
OG_IMAGE_RE = re.compile(r"<meta[^>]+property=[\"']og:image[\"'][^>]+content=[\"'](https?://[^\"']+)[\"']"
                         r"|<meta[^>]+content=[\"'](https?://[^\"']+)[\"'][^>]+property=[\"']og:image[\"']", re.I)
MAX_PAGE_LOOKUPS = 60   # páginas de oferta que se abren por corrida (foto + link de la tienda)
RETAILER_DOMAINS = r"(walmart\.com|target\.com|amazon\.com|bestbuy\.com|gamestop\.com|nintendo\.com|costco\.com|" \
                   r"samsclub\.com|woot\.com|ebay\.com|newegg\.com|meijer\.com|kohls\.com|macys\.com|bjs\.com)"
RETAILER_RE = re.compile(r"https?://(?:www\.)?" + RETAILER_DOMAINS + r"/[^\s\"'<>]+", re.I)
# Links reales (en atributos href o dentro de JSON con \/), nunca el texto recortado que se ve en pantalla
HREF_RETAILER_RE = re.compile(r"(?:href|data-href|data-url)=[\"'](https?://(?:www\.)?" + RETAILER_DOMAINS + r"/[^\"']+)[\"']", re.I)
JSON_RETAILER_RE = re.compile(r"https?:\\/\\/(?:www\.)?" + RETAILER_DOMAINS + r"\\/[^\"'\s<>]+", re.I)
DOMAIN_STORE = {"walmart.com": "Walmart", "target.com": "Target", "amazon.com": "Amazon", "bestbuy.com": "Best Buy",
                "gamestop.com": "GameStop", "nintendo.com": "Nintendo", "costco.com": "Costco",
                "samsclub.com": "Sam's Club", "woot.com": "Woot", "ebay.com": "eBay", "newegg.com": "Newegg",
                "meijer.com": "Meijer", "kohls.com": "Kohl's", "macys.com": "Macy's", "bjs.com": "BJ's"}
LINK_VERSION = 3
U2_RE = re.compile(r"[?&](?:amp;)?u2=([^&\"'\s<>]+)", re.I)
BAD_IMG = re.compile(r"avatar|logo|icon|pixel|spacer|emoji|badge|\.gif", re.I)


def _find_image(raw):
    """Busca la foto del producto dentro del item del RSS (img, media, o URL de imagen)."""
    text = html.unescape(raw)
    for rx in (IMG_TAG_RE, MEDIA_RE, IMG_RE):
        for url in rx.findall(text):
            if not BAD_IMG.search(url):
                return url
    return None


CLICK_RE = re.compile(r"<a\b[^>]*href=[\"'](https://slickdeals\.net/click\?[^\"']+)[\"'][^>]*>", re.I)
WRAP_PARAMS = ("u", "url", "murl", "u2", "u1", "dest", "destination", "dl", "RD_PARM1", "target", "link", "redirect")


BBY_CLICK_RE = re.compile(r"https?://api\.bestbuy\.com/click/[^/]*/(\d{7})", re.I)


def unwrap_url(u, depth=0):
    """Saca el link de la tienda que viene envuelto dentro de un link de afiliado/redirección."""
    if not u or depth > 4:
        return u
    m = BBY_CLICK_RE.match(u)
    if m:
        return f"https://www.bestbuy.com/site/{m.group(1)}.p?skuId={m.group(1)}"
    try:
        if RETAILER_RE.match(u) and "goto." not in urlparse(u).netloc:
            return u
        q = parse_qs(urlparse(u).query)
        for key in WRAP_PARAMS:
            for val in q.get(key, []):
                val = unquote(val)
                if val.startswith("http"):
                    inner = unwrap_url(val, depth + 1)
                    if inner and RETAILER_RE.match(inner):
                        return inner
    except Exception:
        pass
    return u


def resolve_click(url):
    """Sigue el botón "Get Deal" de Slickdeals hasta la tienda. None si no se pudo."""
    try:
        r = requests.get(url, headers=HEADERS, timeout=(6, 10), allow_redirects=True, stream=True)
        chain = [h.headers.get("Location", "") for h in r.history] + [r.url]
        body = ""
        if not RETAILER_RE.match(r.url or ""):
            body = r.raw.read(200_000, decode_content=True).decode("utf-8", "ignore")
        r.close()
        for u in reversed(chain):
            u = unwrap_url(u)
            if u and RETAILER_RE.match(u):
                return _clean_store_url(u)
        m = RETAILER_RE.search(body.replace("\\/", "/"))
        if m:
            return _clean_store_url(unwrap_url(m.group(0)))
    except Exception:
        pass
    return None


def _clean_store_url(u):
    """Deja el link en la página del producto (sin reseñas ni seguimiento). None si está recortado."""
    if not u or "..." in u or "\u2026" in u:
        return None
    u = unwrap_url(u)
    try:
        parsed = urlparse(u)
        host, path = parsed.netloc.lower(), parsed.path
        if "amazon." in host:
            m = re.search(r"/(?:dp|gp/product|product-reviews)/([A-Z0-9]{10})", path)
            return f"https://www.amazon.com/dp/{m.group(1)}" if m else u
        if "walmart." in host:
            m = re.search(r"/(?:ip|reviews/product)/(?:[^/]+/)?(\d{5,})", path)
            return f"https://www.walmart.com/ip/{m.group(1)}" if m else u
        if "target." in host:
            m = re.search(r"(A-\d{5,})", path)
            return f"https://www.target.com/p/-/{m.group(1)}" if m else u
        if "bestbuy." in host:
            m = re.search(r"(?:skuId=|/)(\d{7})(?:\.p|$|\?)", u)
            return f"https://www.bestbuy.com/site/{m.group(1)}.p?skuId={m.group(1)}" if m else u.split("#")[0]
        return u.split("#")[0]
    except Exception:
        return u


def _deal_page(url):
    """Abre la página de la oferta: foto, tienda real, link directo (siguiendo "Get Deal"),
    y además el precio real que pone Slickdeals y si la oferta ya venció."""
    image = store_url = store = click = None
    info = {}
    try:
        r = requests.get(url, headers=HEADERS, timeout=(6, 12))
        if r.status_code != 200:
            return None, None, None, None, info
        page = r.text
        fp = re.search(r'"finalPrice":"?([\d,]+(?:\.\d+)?)', page)
        lp = re.search(r'"listPrice":"?([\d,]+(?:\.\d+)?)', page)
        ex = re.search(r'"isExpiredDeal":"?(Yes|No|true|false)', page, re.I)
        if fp:
            info["price"] = float(fp.group(1).replace(",", ""))
        if lp:
            info["list"] = float(lp.group(1).replace(",", ""))
        if ex:
            info["expired"] = ex.group(1).lower() in ("yes", "true")
        pc = re.search(r'"primaryCategory":"([^"]*)"', page)
        sc = re.search(r'"subCategory":"([^"]*)"', page)
        if pc or sc:
            cat = f"{pc.group(1) if pc else ''} {sc.group(1) if sc else ''}"
            info["category_ok"] = bool(re.search(r"video games|nintendo|gaming|toys", cat, re.I))
        m = OG_IMAGE_RE.search(page)
        if m:
            img = html.unescape(m.group(1) or m.group(2))
            image = None if BAD_IMG.search(img) else img
        m = re.search(r"data-storename=[\"']([^\"']+)[\"']", page)
        if m:
            store = html.unescape(m.group(1)).strip()
        cm = CLICK_RE.search(page)
        if cm:
            click = html.unescape(cm.group(1))
            store_url = resolve_click(click)
        if not store_url:
            candidates = [unquote(unquote(html.unescape(raw))) for raw in U2_RE.findall(page)]
            candidates += [html.unescape(m.group(1)) for m in HREF_RETAILER_RE.finditer(page)]
            candidates += [m.group(0).replace("\\/", "/") for m in JSON_RETAILER_RE.finditer(page)]
            for cand in candidates:
                if RETAILER_RE.match(cand):
                    store_url = _clean_store_url(cand)
                    if store_url:
                        break
        if not store_url and not click and DEBUG_DIR is not None and not (DEBUG_DIR / "slickdeals.html").exists():
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / "slickdeals.html").write_text(page[:400_000], encoding="utf-8")
    except requests.RequestException:
        pass
    return image, store_url, store, click, info


def _now():
    return datetime.datetime.now(datetime.timezone.utc)


def _parse_date(text):
    try:
        return email.utils.parsedate_to_datetime(text).astimezone(datetime.timezone.utc)
    except Exception:
        pass
    try:  # Atom / ISO 8601 (YouTube)
        return datetime.datetime.fromisoformat(text.strip().replace("Z", "+00:00")).astimezone(datetime.timezone.utc)
    except Exception:
        return _now()


# Códigos de descuento: "apply promo code ABC123", "w/ code SAVE30"... (el código va en mayúsculas/números)
CODE_RE = re.compile(r"(?i:\b(?:promo(?:tional)?|coupon|discount|checkout)\s+code|\b(?:w/|with|use|using|apply|enter)\s+code)"
                     r":?\s*[*\"“”'‘’]*([A-Z0-9][A-Z0-9_\-]{2,24})(?![a-z])")
CODE_STOP = {"AND", "THE", "FOR", "FREE", "OFF", "AT", "CHECKOUT", "REQUIRED", "NEEDED", "BELOW", "ABOVE", "FROM", "CODE"}
_MESES = {m: i + 1 for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split())}
CODE_END_RE = re.compile(r"(?:through|thru|until|till|expires?(?:\s+on)?|expiring|ends?(?:\s+on)?|ending|valid\s+(?:to|thru|through|until))"
                         r"\s+(?:(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+)?"
                         r"(?:(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?|"
                         r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+(\d{1,2})(?:st|nd|rd|th)?(?:,?\s+(\d{4}))?)", re.I)


def find_code(text, posted=None):
    """Devuelve (código, vence 'AAAA-MM-DD' o None) si el texto de la oferta trae un código de descuento."""
    code, pos = None, 0
    for m in CODE_RE.finditer(text or ""):
        c = m.group(1).strip("-_")
        if c in CODE_STOP or len(c) < 3 or (len(c) < 4 and not any(ch.isdigit() for ch in c)):
            continue
        code, pos = c, m.start()
        break
    if not code:
        return None, None
    until = None
    base = (posted or _now()).date()
    m = CODE_END_RE.search(text[max(0, pos - 250):pos + 350])    # solo fechas dichas junto al código
    if m:
        try:
            if m.group(1):
                mo, day, yr = int(m.group(1)), int(m.group(2)), m.group(3)
            else:
                mo, day, yr = _MESES[m.group(4).lower()[:3]], int(m.group(5)), m.group(6)
            year = (int(yr) + 2000 if yr and int(yr) < 100 else int(yr)) if yr else base.year
            dt = datetime.date(year, mo, day)
            if not yr and (base - dt).days > 60:       # "through 1/5" publicado en diciembre -> enero del año siguiente
                dt = datetime.date(year + 1, mo, day)
            if (dt - base).days <= 120:
                until = dt.isoformat()
        except (ValueError, KeyError):
            pass
    return code, until


def promo_until(text, posted=None):
    """Fecha de fin dicha en el texto ("Valid thru 11/30"), como 'AAAA-MM-DD', o None."""
    m = CODE_END_RE.search(text or "")
    if not m:
        return None
    base = (posted or _now()).date()
    try:
        if m.group(1):
            mo, day, yr = int(m.group(1)), int(m.group(2)), m.group(3)
        else:
            mo, day, yr = _MESES[m.group(4).lower()[:3]], int(m.group(5)), m.group(6)
        year = (int(yr) + 2000 if yr and int(yr) < 100 else int(yr)) if yr else base.year
        dt = datetime.date(year, mo, day)
        if not yr and (base - dt).days > 60:
            dt = datetime.date(year + 1, mo, day)
        return dt.isoformat() if (dt - base).days <= 120 else None
    except (ValueError, KeyError):
        return None


def code_expired(d):
    """El código ya venció (se da todo ese día por válido, hora del Pacífico)."""
    u = d.get("code_until")
    return bool(u) and (_now() - datetime.timedelta(hours=8)).date().isoformat() > u


def _text(raw):
    t = html.unescape(html.unescape(raw))
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", t)).strip()


def _items(url):
    r = requests.get(url, headers=HEADERS, timeout=25)
    r.raise_for_status()
    root = ET.fromstring(r.content)
    for item in root.iter("item"):
        raw = ET.tostring(item, encoding="unicode")
        yield {
            "title": html.unescape((item.findtext("title") or "").strip()),
            "link": (item.findtext("link") or "").strip(),
            "date": _parse_date(item.findtext("pubDate") or ""),
            "image": _find_image(raw),
            "desc": _text(raw),
        }


def _store(title):
    low = title.lower()
    found = []
    for s in STORES:
        if s == "Nintendo":
            # "Nintendo Switch" no es una tienda; solo cuenta "My Nintendo Store" / "Nintendo Store"
            m = list(re.finditer(r"(my )?nintendo (store|\.com)", low))
            if m:
                found.append((m[-1].start(), s))
        else:
            m = list(re.finditer(r"\b" + re.escape(s.lower()) + r"\b", low))
            if m:
                found.append((m[-1].start(), s))
    return max(found)[1] if found else "Slickdeals"


# El enlace de Slickdeals suele traer la tienda en la dirección: ".../...-at-walmart", "-amazon-"
SLUG_STORE = [("walmart", "Walmart"), ("amazon", "Amazon"), ("target", "Target"), ("best-buy", "Best Buy"),
              ("bestbuy", "Best Buy"), ("gamestop", "GameStop"), ("costco", "Costco"), ("sams-club", "Sam's Club"),
              ("woot", "Woot"), ("newegg", "Newegg"), ("my-nintendo", "Nintendo"), ("nintendo-store", "Nintendo")]


def store_from_slug(url):
    """Tienda adivinada desde la dirección de la oferta en Slickdeals (no abre nada)."""
    try:
        slug = urlparse(url).path.lower()
    except Exception:
        return None
    if "slickdeals.net" not in (url or ""):
        return None
    for key, name in SLUG_STORE:
        if key in slug:
            return name
    return None


def store_from_url(url):
    try:
        host = urlparse(url).netloc.lower().removeprefix("www.")
        for dom, name in DOMAIN_STORE.items():
            if host == dom or host.endswith("." + dom):
                return name
    except Exception:
        pass
    return None


# "+ $9 Walmart Cash", "$10 off", "$5 credit", "w/ $20 gift card"... no son el precio del producto
BONUS_RE = re.compile(r"(?:\+|w/|with|get|and|plus)?\s*\$\s?[\d,]+(?:\.\d{1,2})?\s*(?:in\s+)?"
                      r"(?:walmart cash|target circle|best buy rewards?|my best buy|amazon credit|cash\s?back|"
                      r"(?:store |promo |bonus |digital )?credit|e?gift ?cards?|rewards?|bonus|off\b|coupon|savings|"
                      r"back\b|instant savings)", re.I)
SAVE_RE = re.compile(r"\b(?:save|extra|additional)\s+\$\s?[\d,]+(?:\.\d{1,2})?", re.I)


def _prices(title):
    values = []
    title = SAVE_RE.sub(" ", BONUS_RE.sub(" ", title))
    for v in PRICE_RE.findall(title):
        try:
            values.append(float(v.replace(",", "")))
        except ValueError:
            pass
    if not values:
        return None, None
    price = values[0]
    higher = [v for v in values[1:] if v > price]
    return price, (max(higher) if higher else None)


RECHECK_H = 6
REFURB_DAYS = 2


def _apply_real_price(d):
    if d.get("real_price"):
        d["price"] = d["real_price"]
        d["old_price"] = d.get("real_old")


# Errores de precio: Slickdeals los marca en el título, o el descuento es enorme (85 % o más)
GLITCH_RE = re.compile(r"price mistake|price error|pricing error|pricing mistake|price glitch|\bglitch\b|"
                       r"possible mistake|misprice", re.I)
GLITCH_PCT = 85


def _disc(d):
    p, o = d.get("price"), d.get("old_price")
    return round((1 - p / o) * 100) if p and o and o > p else 0


def fetch_deals(previous, log):
    """Junta ofertas nuevas con las de antes y quita las de más de KEEP_DAYS días."""
    deals = {d["id"]: d for d in previous}
    ok = 0
    for url in DEAL_FEEDS:
        try:
            for it in _items(url):
                t = it["title"]
                if not it["link"] or IS_DIGITAL.search(t):
                    continue
                pokemon_merch = bool(IS_POKEMON.search(t) and not IS_SWITCH.search(t)
                                     and IS_POKEMON_MERCH.search(t) and not IS_NOT_POKEMON_DEAL.search(t))
                if not (IS_SWITCH.search(t) or IS_AMIIBO.search(t) or pokemon_merch):
                    continue
                # "Switch" sin decir Nintendo (ej. un switch de red "Switch 2") -> se confirma con la
                # categoría de la oferta en Slickdeals antes de mostrarlo
                needs_cat = not (IS_NINTENDO_WORD.search(t) or IS_POKEMON.search(t) or NINTENDO_HINT.search(t))
                price, old = _prices(t)
                did = hashlib.md5(it["link"].encode()).hexdigest()[:12]
                prev = deals.get(did) or {}
                image = it["image"] or prev.get("image")
                deals[did] = {
                    "id": did,
                    "title": t,
                    "price": price,
                    "old_price": old,
                    "store": _store(t) if _store(t) != "Slickdeals" else (store_from_slug(it["link"]) or "Slickdeals"),
                    "kind": "merch" if pokemon_merch else ("hardware" if IS_HARDWARE.search(t) else "game"),
                    "collector": bool(IS_COLLECTOR.search(t)),
                    "url": it["link"],
                    "image": image,
                    "posted": it["date"].isoformat(timespec="seconds"),
                    "needs_cat": needs_cat,
                    "refurb": bool(IS_REFURB.search(t)),
                }
                code, until = find_code(it.get("desc"), it["date"])
                if code:
                    deals[did]["code"], deals[did]["code_until"] = code, until
                for k in ("store_url", "page_checked", "link_v", "store", "checked_at", "expired", "real_price", "real_old",
                          "category_ok"):
                    if k in prev:
                        deals[did][k] = prev[k]
            ok += 1
        except Exception as e:
            log(f"  fuente de ofertas falló ({e.__class__.__name__}): {url[:70]}")
    for d in deals.values():   # links viejos cortados o de reseñas: fuera
        su = d.get("store_url")
        if su and ("..." in su or "/reviews/" in su or "\u2026" in su):
            d.pop("store_url", None)
            d.pop("link_v", None)
    for d in list(deals.values()):
        t = d.get("title", "")
        # las guardadas de antes también pasan por los filtros nuevos
        d["refurb"] = bool(IS_REFURB.search(t))
        if "needs_cat" not in d:
            d["needs_cat"] = not (IS_NINTENDO_WORD.search(t) or IS_POKEMON.search(t) or NINTENDO_HINT.search(t))
        if d.get("store") in (None, "Slickdeals") and not d.get("store_url"):
            d["store"] = store_from_slug(d.get("url", "")) or d.get("store") or "Slickdeals"
        _apply_real_price(d)   # precio de la página de Slickdeals (más fiable que el título)
    cutoff = _now() - datetime.timedelta(days=KEEP_DAYS)
    # Reacondicionadas: Best Buy les cambia el precio rápido y el vigilante no puede ver su página,
    # así que solo se muestran 2 días desde que se publicaron.
    refurb_cutoff = _now() - datetime.timedelta(days=REFURB_DAYS)
    fresh = [d for d in deals.values()
             if datetime.datetime.fromisoformat(d["posted"]) >= (refurb_cutoff if d.get("refurb") else cutoff)]
    fresh.sort(key=lambda d: d["posted"], reverse=True)
    fresh = fresh[:MAX_DEALS]

    # Abrir la página de cada oferta nueva: foto (si falta) y link directo a la tienda
    lookups = 0
    t0 = time.monotonic()
    def due(d):
        if not (d.get("page_checked") and d.get("link_v") == LINK_VERSION):
            return True
        try:   # cada 6 horas se vuelve a mirar si sigue activa y a qué precio
            hours = 2 if (d.get("refurb") or d.get("code")) else RECHECK_H   # las reacondicionadas se acaban rápido
            return _now() - datetime.datetime.fromisoformat(d["checked_at"]) > datetime.timedelta(hours=hours)
        except (KeyError, ValueError):
            return True
    # Orden para abrir páginas: primero las nunca revisadas; dentro de esas, primero las que no tienen
    # ningún link usable (hay que abrirlas o se pierden), luego mayor descuento y precio más bajo
    # (los doorbusters). Al final, las ya revisadas por antigüedad.
    def _needs_link(d):
        return not d.get("store_url") and d.get("store") not in STORE_SEARCH

    def _order_key(d):
        nuevo = not d.get("checked_at")
        return (bool(d.get("checked_at")),
                0 if (nuevo and _needs_link(d)) else 1,
                -_disc(d) if nuevo else 0,
                (d.get("price") or 99999) if nuevo else 0,
                d.get("checked_at") or "")
    for d in sorted(fresh, key=_order_key):
        if d.get("expired") or not due(d) or lookups >= MAX_PAGE_LOOKUPS:
            continue
        if time.monotonic() - t0 > LINKS_BUDGET_S:
            log("  tiempo de búsqueda de links agotado; sigue en la próxima corrida")
            break
        lookups += 1
        img, store_url, store, click, info = _deal_page(d["url"])
        if info:
            d["checked_at"] = _now().isoformat(timespec="seconds")
            if "category_ok" in info:
                d["category_ok"] = info["category_ok"]
            if info.get("expired"):
                d["expired"] = True
                log(f"  oferta vencida, se quita: {d['title'][:60]}")
            if info.get("price"):
                d["real_price"] = info["price"]
                d["real_old"] = info["list"] if info.get("list", 0) > info["price"] else None
                _apply_real_price(d)
        if img and not d.get("image"):
            d["image"] = img
        if d.get("page_checked") and d.get("link_v") == LINK_VERSION:
            time.sleep(1)
            continue        # el link ya lo teníamos: solo se revisó precio y si venció
        d.pop("store_url", None)
        if store:
            d["store"] = store
        if store_url:
            d["store_url"] = store_url
            d["store"] = store_from_url(store_url) or d["store"]
        elif click:
            d["store_url"] = click   # el botón de Slickdeals te deja directo en la tienda
        d["page_checked"] = True
        d["link_v"] = LINK_VERSION
        time.sleep(1)
    expired = sum(1 for d in fresh if d.get("expired"))
    if expired:
        log(f"  {expired} ofertas vencidas no salen en la app")
    with_img = sum(1 for d in fresh if d.get("image"))
    with_link = sum(1 for d in fresh if d.get("store_url"))
    log(f"ofertas: {len(fresh)}, con foto: {with_img}, con link directo: {with_link} "
        f"(fuentes que respondieron: {ok}/{len(DEAL_FEEDS)})")
    return fresh, ok > 0


def _clean_summary(text):
    """Descripción del video sin links, hashtags ni líneas de ESRB/redes; máx. ~700 letras."""
    keep = []
    for line in (text or "").splitlines():
        line = line.strip()
        low = line.lower()
        if not line or "http" in low or line.startswith("#") or "esrb" in low or low.startswith(("subscribe", "follow", "©")):
            continue
        keep.append(line)
    out = " ".join(keep)
    return (out[:700].rsplit(" ", 1)[0] + "…") if len(out) > 700 else out


def _yt_get(url, log):
    """YouTube a veces le niega el feed a los servidores: se prueba el canal, la lista de subidas y la página de videos."""
    cid = re.search(r"channel_id=(UC[\w-]+)", url).group(1)
    tries = [url, f"https://www.youtube.com/feeds/videos.xml?playlist_id=UU{cid[2:]}"]
    for u in tries:
        for attempt in range(2):
            try:
                r = requests.get(u, headers=YT_HEADERS, timeout=(6, 20))
                if r.status_code == 200 and b"<entry" in r.content:
                    return ("atom", r.content)
                log(f"  YouTube {r.status_code} ({len(r.content)} bytes): {u[-40:]}")
            except requests.RequestException as e:
                log(f"  YouTube falló ({e.__class__.__name__}): {u[-40:]}")
            time.sleep(2)
    try:   # último recurso: la página pública de videos del canal
        r = requests.get(f"https://www.youtube.com/channel/{cid}/videos", headers=YT_HEADERS, timeout=(6, 20))
        if r.status_code == 200:
            return ("page", r.text)
        log(f"  YouTube página {r.status_code}")
    except requests.RequestException as e:
        log(f"  YouTube página falló ({e.__class__.__name__})")
    return (None, None)


def _yt_page_entries(page):
    """Videos de la página del canal (formato nuevo de YouTube: lockupViewModel; el viejo: videoRenderer)."""
    seen = set()
    pats = [r'"lockupViewModel":\{"contentImage".*?"contentId":"([\w-]{11})".*?'
            r'"lockupMetadataViewModel":\{"title":\{"content":"((?:[^"\\]|\\.)*)"',
            r'"videoRenderer":\{"videoId":"([\w-]{11})".*?"title":\{"runs":\[\{"text":"((?:[^"\\]|\\.)*)"']
    units = {"minute": 60, "hour": 3600, "day": 86400, "week": 604800, "month": 2592000, "year": 31536000}
    for pat in pats:
        for m in re.finditer(pat, page, re.S):
            vid, title = m.group(1), m.group(2)
            if vid in seen:
                continue
            seen.add(vid)
            try:
                title = json.loads(f'"{title}"')
            except ValueError:
                pass
            date = None
            nxt = page.find('"lockupViewModel":{', m.end())
            ago = re.search(r'"(?:content|simpleText)":"(?:Streamed )?(\d+) (minute|hour|day|week|month|year)s? ago"',
                            page[m.end():nxt if nxt > 0 else m.end() + 20000])
            if ago:
                date = _now() - datetime.timedelta(seconds=int(ago.group(1)) * units[ago.group(2)])
            yield {"title": title, "link": f"https://www.youtube.com/watch?v={vid}", "date": date,
                   "image": f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg", "summary": ""}
            if len(seen) >= 15:
                return
        if seen:
            return
    if DEBUG_DIR is not None:      # no se entendió la página: guardar copia para revisarla
        DEBUG_DIR.mkdir(exist_ok=True)
        (DEBUG_DIR / "youtube.html").write_text(page[:600_000], encoding="utf-8")


def _atom_entries(content):
    root = ET.fromstring(content)
    for e in root.iter(ATOM + "entry"):
        link = e.find(ATOM + "link")
        group = e.find(MEDIA + "group")
        thumb = group.find(MEDIA + "thumbnail") if group is not None else None
        vid = e.findtext(YT + "videoId")
        image = f"https://i.ytimg.com/vi/{vid}/hqdefault.jpg" if vid else (thumb.get("url") if thumb is not None else None)
        yield {
            "title": html.unescape((e.findtext(ATOM + "title") or "").strip()),
            "link": link.get("href") if link is not None else "",
            "date": _parse_date(e.findtext(ATOM + "published") or ""),
            "image": image,
            "summary": _clean_summary(group.findtext(MEDIA + "description") if group is not None else ""),
        }


def fetch_aldia(log):
    """Noticias de Nintendo de aldiard.com (sección Videojuegos), con texto en español e inglés."""
    try:
        r = requests.get(ALDIA_JSON, headers=HEADERS, timeout=(6, 25))
        r.raise_for_status()
        data = r.json()
    except Exception as e:
        log(f"  Al Día RD no respondió ({e.__class__.__name__})")
        return None
    out = []
    for n in data if isinstance(data, list) else []:
        if n.get("seccion") != "Videojuegos" or n.get("oculta") or not n.get("id"):
            continue
        hay = " ".join([n.get("titulo", ""), n.get("titulo_original", ""), n.get("dominio", ""), n.get("resumen", "")])
        if not ALDIA_NINTENDO.search(hay) or len((n.get("titulo") or "").split()) < 4:
            continue
        en = n.get("en") or {}
        video = (n.get("video") or {}).get("id")
        foto = (n.get("foto") or {}).get("url")
        image = f"https://i.ytimg.com/vi/{video}/hqdefault.jpg" if video and (not foto or "social-share" in foto) else foto
        out.append({
            "id": "aldia-" + n["id"],
            "title": n.get("titulo", ""),
            "summary": n.get("gancho") or n.get("resumen") or "",
            "lang": "es",
            "source": n.get("fuente") or "Nintendo",
            "url": ALDIA_BASE + f"/n/{n['id']}.html",
            "image": image,
            "posted": n.get("fecha"),
            "video": f"https://www.youtube.com/watch?v={video}" if video else None,
            "es": {"title": n.get("titulo", ""), "summary": n.get("gancho") or n.get("resumen") or "",
                   "body": n.get("parrafos") or [], "url": ALDIA_BASE + f"/n/{n['id']}.html"},
            "en": {"title": en.get("titulo") or "", "summary": en.get("gancho") or "",
                   "body": en.get("parrafos") or [], "url": ALDIA_BASE + f"/en/n/{n['id']}.html"} if en.get("titulo") else None,
        })
    log(f"  Al Día RD: {len(out)} noticias de Nintendo")
    return out


def fetch_news(previous, log_main):
    lines = []

    def log(msg):        # también queda en debug/news.log para ver qué pasó con YouTube
        lines.append(msg)
        log_main(msg)

    try:
        return _fetch_news(previous, log)
    finally:
        if DEBUG_DIR is not None:
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / "news.log").write_text(_now().isoformat(timespec="seconds") + "\n" + "\n".join(lines) + "\n",
                                                 encoding="utf-8")


def _fetch_news(previous, log):
    news = []
    old_items = {n["id"]: n for n in previous or []}
    seeded_before = any(n.get("seeded") for n in previous or [])

    def video_date(it, idx):
        """Fecha del video. YouTube no le da la fecha a GitHub, así que: la primera vez se reparten hacia atrás
        en el orden del canal (el más nuevo primero); después, cada video nuevo entra con la hora en que apareció."""
        if it["date"]:
            return it["date"].isoformat(timespec="seconds"), True
        old = old_items.get(hashlib.md5(it["link"].encode()).hexdigest()[:12]) or {}
        if old.get("seeded") or old.get("date_ok"):
            return old["posted"], bool(old.get("date_ok"))
        when = _now() if seeded_before else _now() - datetime.timedelta(hours=8 * (idx + 1))
        return when.isoformat(timespec="seconds"), False
    aldia = fetch_aldia(log)
    if aldia is None:  # si no respondió, se quedan las que ya teníamos
        aldia = [n for n in previous or [] if str(n.get("id", "")).startswith("aldia-")]
    news += aldia
    for source, url, lang in NEWS_FEEDS:
        try:
            if "youtube.com/feeds" in url:
                kind, content = _yt_get(url, log)
                entries = list(_atom_entries(content)) if kind == "atom" else list(_yt_page_entries(content)) if kind == "page" else []
                log(f"  {source} (YouTube): {len(entries)} videos" + (" desde la página del canal" if kind == "page" else ""))
            else:
                entries = list(_items(url))
            for idx, it in enumerate(entries):
                if not it["link"] or "#shorts" in it["title"].lower() or YT_SKIP.search(it["title"]):
                    continue
                posted, date_ok = video_date(it, idx)
                news.append({
                    "id": hashlib.md5(it["link"].encode()).hexdigest()[:12],
                    "date_ok": date_ok,
                    "seeded": True,
                    "title": it["title"],
                    "summary": it.get("summary") or "",
                    "lang": lang,
                    "source": source,
                    "url": it["link"],
                    "image": it["image"],
                    "posted": posted,
                })
        except Exception as e:
            log(f"  fuente de noticias falló ({e.__class__.__name__}): {source}")
    yt = [n for n in news if not n["id"].startswith("aldia-")]
    if not yt:
        news += [n for n in previous or [] if "youtube.com" in n.get("url", "")]
    if not news:
        # nunca dejar noticias de sitios no oficiales guardadas de antes
        return [n for n in previous or [] if "youtube.com" in n.get("url", "")]
    # el mismo video que ya trae una noticia de Al Día RD no se repite
    videos = {n.get("video") for n in news if n.get("video")}
    news = [n for n in news if n["id"].startswith("aldia-") or n["url"] not in videos]
    news.sort(key=lambda n: n.get("posted") or "", reverse=True)
    # las de Al Día RD (texto completo en los dos idiomas) siempre se quedan; los videos llenan el resto
    keep = [n for n in news if n["id"].startswith("aldia-")]
    rest = [n for n in news if not n["id"].startswith("aldia-")][:max(0, MAX_NEWS - len(keep))]
    news = sorted(keep + rest, key=lambda n: n.get("posted") or "", reverse=True)
    log(f"noticias: {len(news)}")
    return news


# ------------------------------------------------------------------ Deku Deals
# Lista de juegos FÍSICOS de Switch 2 ordenada por fecha de salida: sirve para
# Lanzamientos, ediciones de coleccionista y descuentos. Se revisa como mucho
# una vez por hora y los links pasan por Deku Deals (así reciben su comisión).

DEKU_BASE = "https://www.dekudeals.com/switch-2-physical-games"
# La lista de arriba solo trae juegos con el juego completo en el cartucho. Los "game-key card"
# (la caja trae una tarjeta y el juego se descarga) están en esta otra lista, toda en una página.
DEKU_GKC = "https://www.dekudeals.com/guides/about-game-key-card-games?sort=release_date"
DEKU_MAX_PAGES = 8              # hasta llegar a juegos que salieron hace más de 60 días
DEKU_PAST_DAYS = 60
DEKU_DEAL_PAGES = 20            # sigue hasta 20 páginas solo para juntar ofertas de juegos más viejos
NINTENDO_HINT = re.compile(r"mario|zelda|pok[eé]mon|kirby|metroid|donkey kong|pikmin|splatoon|fire emblem|"
                           r"xenoblade|animal crossing|yoshi|wario|smash bros|switch sports|nintendo labo|luigi|star fox|"
                           r"kid icarus|tomodachi|rhythm heaven|drag x drive|f-zero|chibi-robo|1-2-switch", re.I)
DEKU_EVERY_MIN = 60
DEKU_HEADERS = {**HEADERS, "User-Agent": "Mozilla/5.0 (compatible; NinStockWatcher/1.0)"}
DEKU_CARD_SPLIT = re.compile(r"<div class=['\"]col d-block['\"]>", re.I)
MONTHS = "January|February|March|April|May|June|July|August|September|October|November|December"
DEKU_DATE_RE = re.compile(r"<div>\s*((?:" + MONTHS + r") \d{1,2}, \d{4}|(?:" + MONTHS + r") \d{4}|"
                          r"(?:Q[1-4]|Spring|Summer|Fall|Winter|Early|Late|Mid)[^<]{0,6}\d{4}|\d{4}|TBA)\s*</div>")
TAG_RE = re.compile(r"<[^>]+>")
PRICE_ANY_RE = re.compile(r"\$\s?([\d,]+(?:\.\d{2})?)")
DEKU_STORES = ["My Nintendo Store", "Nintendo eShop", "Amazon", "Walmart", "Target", "Best Buy", "GameStop",
               "Costco", "Sam's Club", "Woot", "eBay", "Newegg", "Meijer", "Kohl's", "Macy's", "BJ's", "Nintendo"]
DEKU_ITEM_PAGES_PER_RUN = 25
DEKU_OFFERS_EVERY_H = 6


def _num(v):
    try:
        return float(v.replace(",", ""))
    except (ValueError, AttributeError):
        return None


def _iso_date(text):
    for fmt in ("%B %d, %Y",):
        try:
            return datetime.datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            pass
    return None


def parse_deku_cards(page):
    """Una tarjeta por juego: título, foto, link, precio, precio anterior y fecha de salida."""
    cards = []
    for c in DEKU_CARD_SPLIT.split(page)[1:]:
        path = re.search(r"href=['\"](/items/[^'\"]+)['\"]", c)
        title = re.search(r"<h6[^>]*>(.*?)</h6>", c, re.S)
        if not path or not title:
            continue
        img = re.search(r"src=['\"](https://cdn\.dekudeals\.com/images/[^'\"]+)['\"]", c)
        strong = re.search(r"<strong[^>]*>\s*\$\s?([\d,]+(?:\.\d{2})?)\s*</strong>", c)
        strike = re.search(r"<s\b[^>]*>\s*\$\s?([\d,]+(?:\.\d{2})?)\s*</s>", c)
        date = DEKU_DATE_RE.search(re.sub(r"<svg.*?</svg>", "", c, flags=re.S))
        price = _num(strong.group(1)) if strong else None
        old = _num(strike.group(1)) if strike else None
        name = html.unescape(" ".join(TAG_RE.sub(" ", title.group(1)).split()))
        cards.append({
            "id": "deku-" + path.group(1).rsplit("/", 1)[-1],
            "title": name,
            "url": "https://www.dekudeals.com" + path.group(1),
            "image": html.unescape(img.group(1)) if img else None,
            "price": price,
            "old_price": old if (old and price and old > price) else None,
            "release": date.group(1) if date else None,
            "release_date": _iso_date(date.group(1)) if date else None,
            "collector": bool(IS_COLLECTOR.search(name)),
        })
    return cards


def parse_deku_offers(page):
    """Tabla de precios: devuelve (ofertas físicas por tienda, precio digital o None)."""
    offers = {}
    digital = None
    main = page.split("Also available at")[0]   # solo la tabla principal de tiendas
    for row in re.split(r"<tr\b", main, flags=re.I)[1:]:
        row = row.split("</tr>")[0]
        text = html.unescape(" ".join(TAG_RE.sub(" ", row).split()))
        attrs = " ".join(re.findall(r"(?:alt|title|aria-label)=['\"]([^'\"]+)['\"]", row, re.I))
        hay = (text + " " + attrs).lower()
        store = next((st for st in DEKU_STORES if st.lower() in hay), None)
        href = re.search(r"href=['\"]([^'\"]+)['\"]", row, re.I)
        price = PRICE_ANY_RE.search(text)
        if not store or not href or not price:
            continue
        if "eshop" in store.lower() or ("digital" in hay and "physical" not in hay):
            value = _num(price.group(1))
            link = _clean_store_url(html.unescape(href.group(1))) or ""
            if value and (digital is None or value < digital["price"]):
                digital = {"price": value, "url": link if RETAILER_RE.match(link) else ""}
            continue
        url = html.unescape(href.group(1))
        if url.startswith("/"):
            url = "https://www.dekudeals.com" + url
        url = _clean_store_url(url) or url
        if not RETAILER_RE.match(url):
            continue   # solo links directos a la tienda
        name = "Nintendo" if "nintendo" in store.lower() else store
        value = _num(price.group(1))
        if value and (name not in offers or value < offers[name]["price"]):
            offers[name] = {"store": name, "price": value, "url": url}
    return sorted(offers.values(), key=lambda o: o["price"]), digital


def clean_offers(offers):
    """Limpia links guardados de antes (afiliados, envoltorios) y quita los que no son de una tienda."""
    out = []
    for o in offers or []:
        url = _clean_store_url(o.get("url", "")) or ""
        if RETAILER_RE.match(url):
            out.append({**o, "url": url})
    return sorted(out, key=lambda o: o["price"])


def _add_offers(cards, log):
    now = _now()
    opened = 0
    t0 = time.monotonic()
    for d in cards:
        if time.monotonic() - t0 > DEKU_BUDGET_S:
            log("  tiempo de páginas de juegos agotado; sigue en la próxima corrida")
            break
        when = d.get("offers_checked")
        if when:
            try:
                if now - datetime.datetime.fromisoformat(when) < datetime.timedelta(hours=DEKU_OFFERS_EVERY_H):
                    continue
            except ValueError:
                pass
        if opened >= DEKU_ITEM_PAGES_PER_RUN:
            break
        opened += 1
        try:
            r = requests.get(d["url"], headers=DEKU_HEADERS, timeout=(6, 12))
            if r.status_code == 200:
                offers, digital = parse_deku_offers(r.text)
                d["digital"] = digital
                pub = re.search(r"Publisher:\s*(?:<[^>]+>\s*)*([^<\n]+)", r.text)
                if pub:
                    d["publisher"] = html.unescape(pub.group(1)).strip()
                    d["nintendo"] = "nintendo" in d["publisher"].lower()
                if DEBUG_DIR is not None and opened == 1 and (not offers or not (DEBUG_DIR / "deku_item.html").exists()):
                    DEBUG_DIR.mkdir(exist_ok=True)
                    (DEBUG_DIR / "deku_item.html").write_text(r.text[:400_000], encoding="utf-8")
                d["offers"] = offers
            d["offers_checked"] = now.isoformat(timespec="seconds")
        except Exception as e:
            log(f"  Deku Deals (página del juego) falló ({e.__class__.__name__})")
        time.sleep(2)
    log(f"Deku Deals: {sum(1 for d in cards if d.get('offers'))}/{len(cards)} juegos con precio por tienda")


def fetch_deku(previous, last_checked, log, previous_archive=None):
    """Devuelve (tarjetas, cuándo_se_revisó, archivo). Respeta el intervalo de 1 hora.
    tarjetas = lanzamientos (próximos y de los últimos 60 días); archivo = juegos más viejos que están en oferta."""
    now = _now()
    previous_archive = previous_archive or []
    for c in previous + previous_archive:   # links guardados de antes: limpiar siempre
        c["offers"] = clean_offers(c.get("offers"))
    if last_checked and previous:
        try:
            if now - datetime.datetime.fromisoformat(last_checked) < datetime.timedelta(minutes=DEKU_EVERY_MIN):
                return previous, last_checked, previous_archive
        except ValueError:
            pass
    before = {c["id"]: c for c in previous_archive + previous}
    cards, archive, seen = [], [], set()
    cutoff = (now - datetime.timedelta(days=DEKU_PAST_DAYS)).date().isoformat()
    past_cutoff = False
    for i in range(DEKU_DEAL_PAGES):
        url = DEKU_BASE if i == 0 else f"{DEKU_BASE}?page={i + 1}"
        try:
            r = requests.get(url, headers=DEKU_HEADERS, timeout=(6, 15))
            if r.status_code != 200:
                log(f"  Deku Deals respondió HTTP {r.status_code}")
                continue
            page_cards = parse_deku_cards(r.text)
            if i == 0 and DEBUG_DIR is not None and not page_cards:
                DEBUG_DIR.mkdir(exist_ok=True)
                (DEBUG_DIR / "deku.html").write_text(r.text[:400_000], encoding="utf-8")
            for c in page_cards:
                if c["id"] in seen:
                    continue
                seen.add(c["id"])
                old = before.get(c["id"], {})
                for k in ("offers", "offers_checked", "first_seen", "publisher", "digital"):
                    if k in old:
                        c[k] = old[k]
                c["offers"] = clean_offers(c.get("offers"))
                c.setdefault("first_seen", now.isoformat(timespec="seconds"))
                c["nintendo"] = bool(re.search(r"nintendo", c.get("publisher", ""), re.I)) or \
                    (not c.get("publisher") and bool(NINTENDO_HINT.search(c["title"])))
                if past_cutoff or (c.get("release_date") and c["release_date"] < cutoff and i >= DEKU_MAX_PAGES):
                    if c.get("old_price"):        # más viejo: solo interesa si está rebajado
                        archive.append(c)
                else:
                    cards.append(c)
            time.sleep(2)
            dated = [c["release_date"] for c in page_cards if c.get("release_date")]
            if not page_cards:
                break
            if dated and max(dated) < cutoff:
                past_cutoff = True                # de aquí en adelante, solo ofertas
        except Exception as e:
            log(f"  Deku Deals falló ({e.__class__.__name__})")
    # Juegos en game-key card (también son físicos)
    gkc = 0
    try:
        r = requests.get(DEKU_GKC, headers=DEKU_HEADERS, timeout=(6, 20))
        page_cards = parse_deku_cards(r.text) if r.status_code == 200 else []
        if not page_cards and DEBUG_DIR is not None:
            DEBUG_DIR.mkdir(exist_ok=True)
            (DEBUG_DIR / "deku_gkc.html").write_text(r.text[:400_000], encoding="utf-8")
        for c in page_cards:
            if c["id"] in seen:
                continue
            seen.add(c["id"])
            old = before.get(c["id"], {})
            for k in ("offers", "offers_checked", "first_seen", "publisher", "digital"):
                if k in old:
                    c[k] = old[k]
            c["offers"] = clean_offers(c.get("offers"))
            c.setdefault("first_seen", now.isoformat(timespec="seconds"))
            c["game_key"] = True
            c["nintendo"] = bool(re.search(r"nintendo", c.get("publisher", ""), re.I)) or \
                (not c.get("publisher") and bool(NINTENDO_HINT.search(c["title"])))
            if c.get("release_date") and c["release_date"] < cutoff:
                if c.get("old_price"):
                    archive.append(c)
            else:
                cards.append(c)
                gkc += 1
        log(f"Deku Deals: {gkc} juegos en game-key card (de {len(page_cards)} en la lista)")
    except Exception as e:
        log(f"  Deku Deals (game-key cards) falló ({e.__class__.__name__})")
    cards.sort(key=lambda c: c.get("release_date") or "9999", reverse=True)
    if not cards:
        log("Deku Deals: sin datos nuevos, se mantienen los anteriores")
        return previous, now.isoformat(timespec="seconds"), previous_archive
    log(f"Deku Deals: {len(cards)} juegos físicos de Switch 2 "
        f"({sum(1 for c in cards if c['old_price'])} con descuento, {sum(1 for c in cards if c['collector'])} de coleccionista)"
        f" + {len(archive)} juegos más viejos en oferta")
    _add_offers(cards + archive, log)
    return cards, now.isoformat(timespec="seconds"), archive


def deku_deals(cards):
    """Convierte las tarjetas con descuento en ofertas para Inicio."""
    out = []
    for c in cards:
        if not (c.get("price") and c.get("old_price")):
            continue
        offers = c.get("offers") or []
        best = offers[0] if offers else None
        out.append({
            "id": c["id"],
            "title": c["title"] + " (Nintendo Switch 2)",
            "price": best["price"] if best else c["price"],
            "old_price": c["old_price"],
            "store": best["store"] if best else "Deku Deals",
            "store_url": best["url"] if best else None,
            "offers": offers,
            "kind": "game",
            "collector": c["collector"],
            "url": c["url"],
            "image": c.get("image"),
            "posted": c.get("first_seen"),
            "source": "dekudeals",
            "digital": c.get("digital"),
        })
    return out


# ------------------------------------------------------------------ juntar repetidos
# Una sola oferta por juego: se juntan las de Slickdeals y Deku Deals, se queda el
# precio más bajo de cada tienda y se ordenan de más barata a más cara.
# Solo se usan links directos a la tienda (nunca la página de Slickdeals o Deku Deals).

STORE_SEARCH = {
    "Nintendo": ("https://www.nintendo.com/us/search/", "q"),
    "Walmart": ("https://www.walmart.com/search", "q"),
    "Target": ("https://www.target.com/s", "searchTerm"),
    "Amazon": ("https://www.amazon.com/s", "k"),
    "GameStop": ("https://www.gamestop.com/search/", "q"),
    "Best Buy": ("https://www.bestbuy.com/site/searchpage.jsp", "st"),
    "Costco": ("https://www.costco.com/CatalogSearch", "keyword"),
    "Costco Wholesale": ("https://www.costco.com/CatalogSearch", "keyword"),
    "Sam's Club": ("https://www.samsclub.com/s/", "searchTerm"),
    "Woot": ("https://www.woot.com/search", "q"),
    "Newegg": ("https://www.newegg.com/p/pl", "d"),
}
# Foto genérica de Slickdeals cuando la oferta no trae foto propia
FALLBACK_IMG = re.compile(r"deal-image-fallback|/image-pool/products/|no-?image|placeholder", re.I)


def real_image(url):
    return url if url and not FALLBACK_IMG.search(url) else None


def is_direct(url):
    # "Get Deal at Retailer" = Slickdeals no sabe a qué tienda manda: ese link da error ("you are leaving slickdeals")
    if url and url.startswith("https://slickdeals.net/click") and "trd=Get+Deal+at+Retailer" in url:
        return False
    return bool(url) and (bool(RETAILER_RE.match(url)) or url.startswith("https://slickdeals.net/click"))


DEAL_PREFIX_RE = re.compile(r"^(?:[*|\s]+|select accounts:\s*|woot\s*[-–]\s*|amazon prime members:\s*|"
                            r"prime members:\s*|ymmv:?\s*|in-?store:?\s*)+", re.I)
def clean_name(title):
    t = DEAL_PREFIX_RE.sub("", PRICE_RE.sub(" ", title).strip())
    t = re.sub(r"^invitation only:\s*", "", t, flags=re.I)
    t = re.sub(r"\((?:reg\.?|was|list|orig)[^)]*\)", " ", t, flags=re.I)
    t = re.sub(r"\s(?:at|@|from|via)\s+[A-Z].*$", " ", t)
    t = re.sub(r"\+\s*free\s+(?:shipping|s/h|store pickup).*$", " ", t, flags=re.I)
    t = re.sub(r"\s+w/\s+.*$", " ", t, flags=re.I)
    t = re.sub(r"[-–,:;]\s*$", "", " ".join(t.split()))
    return t.strip(" -–,") or title


KEY_STOP = set("""the a an and or of for with to in on by edition editions nintendo switch ns2edition free s h sh
shipping pickup store various select colors color bundle deal new physical game games set pack pk kit official
licensed""".split())


def _key_tokens(key):
    return set(key.split(":", 1)[1].split()) - KEY_STOP


def game_key(title):
    t = DEAL_PREFIX_RE.sub("", clean_name(title)).lower()
    plat = "s2" if re.search(r"switch\s*2|\bns2\b", t) else "s1"
    t = re.sub(r"\([^)]*\)", " ", t)                        # variantes entre paréntesis: (Various), (Mario or Sonic)
    t = re.sub(r"\b\d[\d,]*\s*-?\s*(?:pc|pcs|piece|pieces)\b", " ", t)   # "2,050-Pc" / "2050-Piece"
    t = re.sub(r"\b20\d\d\b", " ", t)
    t = re.sub(r"nintendo switch 2 edition|switch 2 edition", " ns2edition ", t)
    t = re.sub(r"\((?:nintendo )?switch[^)]*\)", " ", t)
    t = re.sub(r"\b(?:nintendo switch 2|nintendo switch|switch 2|switch|nsw|ns2|game-?key card|physical|"
               r"pre-?order|new|sealed)\b", " ", t)
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return plat + ":" + " ".join(t.split())


def _search_url(store, name):
    if store not in STORE_SEARCH:
        return None
    base, param = STORE_SEARCH[store]
    return base + "?" + param + "=" + quote_plus(name)


def merge_deals(deals):
    groups = {}
    for d in deals:
        if d.get("expired") or code_expired(d) or (d.get("needs_cat") and not d.get("category_ok")) or not_for_app(d):
            continue
        key = game_key(d["title"])
        if d.get("refurb"):
            key = "r" + key        # reacondicionado: tarjeta aparte, nunca junto al producto nuevo
        groups.setdefault(key, []).append(d)
    # juntar los que son el mismo producto escrito distinto (ej. "LEGO Pokémon Pikachu and Poké Ball (72152)")
    keys = list(groups)
    for i, k1 in enumerate(keys):
        if k1 not in groups:
            continue
        t1 = _key_tokens(k1)
        for k2 in keys[i + 1:]:
            if k2 not in groups or k1[:2] != k2[:2]:
                continue
            t2 = _key_tokens(k2)
            if not t1 or not t2:
                continue
            small, big = (t1, t2) if len(t1) <= len(t2) else (t2, t1)
            jac = len(t1 & t2) / len(t1 | t2)
            if jac >= 0.75 or (len(small) >= 3 and small <= big):
                groups[k1].extend(groups.pop(k2))
                t1 = t1 | t2
    out = []
    for key, items in groups.items():
        offers = {}

        def add(store, price, url):
            if not store or price is None:
                return
            if not is_direct(url):
                url = _search_url(store, clean_name(items[0]["title"]))
            if not url:
                return
            if store not in offers or price < offers[store]["price"]:
                offers[store] = {"store": store, "price": price, "url": url}

        for d in items:
            for o in d.get("offers") or []:
                add(o.get("store"), o.get("price"), o.get("url"))
            if d.get("source") != "dekudeals":
                add(d.get("store"), d.get("price"), d.get("store_url"))
        ranked = sorted(offers.values(), key=lambda o: o["price"])
        image = next((real_image(d.get("image")) for d in items if real_image(d.get("image"))), None)
        if not ranked or not image:
            continue   # sin link bueno a una tienda o sin foto del producto: no se muestra
        best = ranked[0]
        olds = [d["old_price"] for d in items if d.get("old_price")]
        # juegos y accesorios: un "precio normal" de más de $90 no es creíble (viene de vendedores externos);
        # solo se acepta en consolas y ediciones de coleccionista
        es_consola = any(re.search(r"console|system|\boled\b|\blite\b", d.get("title", ""), re.I) for d in items)
        if not es_consola and not any(d.get("collector") for d in items):
            olds = [o for o in olds if o <= 90]
        old = max(olds) if olds and max(olds) > best["price"] else None
        pct = round((1 - best["price"] / old) * 100) if old and best["price"] else 0
        glitch = any(GLITCH_RE.search(d.get("title", "")) for d in items) or pct >= GLITCH_PCT
        deku = next((d for d in items if d.get("source") == "dekudeals"), None)
        name = clean_name((deku or min(items, key=lambda d: len(d["title"])))["title"])
        # código de descuento: solo si es de la oferta que da el mejor precio (misma tienda)
        con_code = next((d for d in items if d.get("code") and d.get("store") == best["store"]
                         and (d.get("price") is None or d["price"] <= best["price"] + 0.01)), None)
        out.append({
            "id": hashlib.md5(key.encode()).hexdigest()[:12],
            "title": name,
            "price": best["price"],
            "old_price": old,
            "store": best["store"],
            "store_url": best["url"],
            "url": best["url"],
            "offers": ranked,
            "image": image,
            "kind": items[0].get("kind", "game"),
            "collector": any(d.get("collector") for d in items),
            "posted": max((d.get("posted") or "") for d in items),
            "digital": next((d["digital"] for d in items if d.get("digital")), None),
            "refurb": any(d.get("refurb") for d in items),
            "glitch": glitch,
            "code": con_code["code"] if con_code else None,
            "code_until": con_code.get("code_until") if con_code else None,
        })
    out.sort(key=lambda d: d["posted"], reverse=True)
    return out


# ------------------------------------------------------------------ productos de Colección vía Deku Deals
def parse_deku_rows(page):
    """Todas las tiendas físicas de la tabla principal, con precio o sin él (sin precio = agotado)."""
    rows = {}
    main = page.split("Also available at")[0]
    for row in re.split(r"<tr\b", main, flags=re.I)[1:]:
        row = row.split("</tr>")[0]
        text = html.unescape(" ".join(TAG_RE.sub(" ", row).split()))
        attrs = " ".join(re.findall(r"(?:alt|title|aria-label)=['\"]([^'\"]+)['\"]", row, re.I))
        hay = (text + " " + attrs).lower()
        store = next((st for st in DEKU_STORES if st.lower() in hay), None)
        if not store or "eshop" in store.lower() or ("digital" in hay and "physical" not in hay):
            continue
        href = re.search(r"href=['\"]([^'\"]+)['\"]", row, re.I)
        url = _clean_store_url(html.unescape(href.group(1))) if href else None
        if url and not RETAILER_RE.match(url):
            url = None
        price = PRICE_ANY_RE.search(text)
        name = "Nintendo" if "nintendo" in store.lower() else store
        value = _num(price.group(1)) if price and "unavailable" not in hay else None
        old = rows.get(name)
        if not old or (value is not None and (old["price"] is None or value < old["price"])):
            rows[name] = {"store": name, "price": value, "url": url or (old or {}).get("url")}
    return list(rows.values())


def fetch_deku_rows(url):
    try:
        r = requests.get(url, headers=DEKU_HEADERS, timeout=(6, 15))
        if r.status_code == 200:
            m = OG_IMAGE_RE.search(r.text)
            img = html.unescape(m.group(1) or m.group(2)) if m else None
            return parse_deku_rows(r.text), img
    except requests.RequestException:
        pass
    return None, None



# ------------------------------------------------------------------ Tecnología y Hogar (pestaña aparte)
# Ofertas de todo lo electrónico (computadoras, TV, mini PC, componentes...) y del hogar.
# La tecnología siempre va arriba; los videojuegos y consolas no entran aquí (van en Inicio).
TECH_FEEDS = [
    "https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1",
    "https://slickdeals.net/newsearch.php?mode=popdeals&searcharea=deals&searchin=first&rss=1",
] + [f"https://slickdeals.net/newsearch.php?mode=frontpage&searcharea=deals&searchin=first&rss=1&q={q}" for q in (
    "laptop", "tv", "monitor", "mini+pc", "mac+mini", "macbook", "ipad", "nvidia", "rtx", "radeon", "ryzen",
    "intel+core", "ssd", "desktop", "gaming+pc", "airpods", "headphones", "router", "dgx+spark",
    "price+mistake", "price+error", "glitch",
    "promo+code", "coupon+code", "sitewide", "storewide", "coupon", "extra+off", "samsung", "lg", "lenovo", "dell", "hp", "sony", "apple", "google+pixel")]

# (categoría, etiqueta, prioridad: más bajo = más arriba, regex)
TECH_CATS = [
    ("pc", "Computadoras", 1, r"\blaptop|notebook|macbook|chromebook|\bdesktop\b|gaming pc|mini pc|mac mini|mac studio|"
                              r"imac|all-in-one|\bnuc\b|dgx spark|workstation|surface (pro|laptop)|tuf gaming|\brog\b|legion|zenbook|"
                              r"vivobook|thinkpad|ideapad|yoga|\bomen\b|victus|predator|nitro|alienware|\bxps\b|inspiron|"
                              r"spectre|envy|pavilion|galaxy book|razer blade|omnibook|elitebook|probook|copilot\+ pc"),
    ("tablet", "Tablets y teléfonos", 5, r"\bipad\b|tablet|galaxy tab|idea ?tab|\btab \w?\d|\biphone\b|galaxy s\d|pixel \d|smartphone|"
                                        r"apple watch|galaxy watch|smartwatch"),
    ("parts", "Componentes", 2, r"\brtx ?\d|\bgtx\b|geforce|radeon|\brx ?\d{4}|graphics card|video card|\bgpu\b|"
                                r"\bryzen\b|intel core|core ultra|\bcpu\b|processor|motherboard|\bddr[45]\b|\bram\b|"
                                r"\bssd\b|\bnvme\b|hard drive|\bhdd\b|power supply|\bpsu\b|nvidia|\bamd\b"),
    ("tv", "Televisores", 3, r"\btv\b|television|\boled\b|\bqled\b|mini-?led|projector|soundbar|roku|fire tv|"
                             r"chromecast|apple tv"),
    ("monitor", "Monitores", 4, r"\bmonitor\b|\b\d{2}\"? (?:\w+ )?(?:gaming )?display\b"),
    ("home", "Hogar", 20, r"vacuum|roomba|robot vac|air fryer|instant pot|pressure cooker|blender|ninja|kitchenaid|keurig|"
                          r"coffee maker|espresso|microwave|refrigerator|fridge|washer|dryer|dishwasher|air purifier|"
                          r"humidifier|space heater|\bfan\b|thermostat|smart plug|smart bulb|ring doorbell|security camera|"
                          r"\bnest\b|alexa|echo (dot|show)|mattress|cookware|knife set|dyson|shark|tool set|drill|"
                          r"\bdewalt\b|milwaukee|ryobi|craftsman|\bego\b|snow|shovel|blower|mower|chainsaw|trimmer|grill|lawn|"
                          r"tape measure"),
    ("audio", "Audio", 6, r"airpods|headphones|earbuds|headset|speaker|bose|sonos|\bjbl\b|beats"),
    ("net", "Redes y accesorios", 7, r"router|mesh wi-?fi|wifi 7|\bnas\b|keyboard|mouse|webcam|usb-?c hub|dock(ing)? station|"
                                     r"charger|power bank|microsd|flash drive|external drive|printer"),
]
TECH_RES = [(c, label, prio, re.compile(rx, re.I)) for c, label, prio, rx in TECH_CATS]
# Cosas que no van en esta pestaña: videojuegos/consolas (van en Inicio), ropa, comida, servicios
TECH_SKIP = re.compile(r"rog ally|legion go|handheld|\b\d+(\.\d+)?-?\s?oz\b|k-?cups?|starbucks|drink|\bcoffee\b(?! maker)|nintendo|switch 2|\bps5\b|playstation|xbox|steam deck|\bgame\b|video game|amiibo|pok[eé]mon|"
                       r"gift card|subscription|\bapp\b|t-?shirt|shoes|jacket|hoodie|\bfood\b|snack|coffee beans|"
                       r"vitamin|supplement|credit card|\bcasino\b", re.I)
TECH_KEEP_DAYS = 5
TECH_MAX = 120
CODE_RECHECK_H = 2       # las ofertas con código se vuelven a mirar cada 2 h; si ya vencieron, se quitan
TECH_LOOKUPS = 25        # páginas de oferta que se abren por corrida (para el link directo y el precio real)


# Promos de toda la tienda ("Samsung: Extra 30% Off w/ code", "40% Off Sitewide"): no traen precio, sino un porcentaje
PROMO_PCT_RE = re.compile(r"(?:up to\s+)?(?:(?:an\s+)?extra\s+)?\d{1,2}%\s*off", re.I)
PROMO_WORD_RE = re.compile(r"site-?wide|store-?wide|entire (?:store|site|order|purchase)|everything|coupon|promo code|\bcode\b", re.I)
PROMO_SKIP = re.compile(r"subscription|subscribers?|members?\b|gift card|credit card|\bcasino\b|\bymmv\b|chase offer|amex offer|"
                        r"tickets?|\bplan\b|audible|rebate", re.I)


def store_promo(title, price, has_code):
    """Texto de la promo ("Extra 30% Off") si la oferta es un descuento general de tienda, sin precio."""
    if price is not None or PROMO_SKIP.search(title):
        return None
    m = PROMO_PCT_RE.search(title)
    if not m or not (has_code or PROMO_WORD_RE.search(title)):
        return None
    return re.sub(r"\s+", " ", m.group(0)).strip().capitalize().replace("% off", "% Off")


TECH_BRANDS = re.compile(r"samsung|\blg\b|lenovo|\bdell\b|\bhp\b|\basus\b|\bacer\b|\bmsi\b|\bsony\b|\bapple\b|"
                         r"google|pixel|motorola|oneplus|anker|ugreen|logitech|razer|corsair|best buy|newegg|"
                         r"b&h|micro center|\bphone\b|\b5g\b|unlocked", re.I)


def tech_category(title, has_code=False):
    if TECH_SKIP.search(title):
        return None
    for c, label, prio, rx in TECH_RES:
        if rx.search(title):
            return c, label, prio
    if GLITCH_RE.search(title):          # error de precio de cualquier otra cosa
        return "otros", "Otros", 15
    if has_code and TECH_BRANDS.search(title):   # código de descuento de una marca/tienda de tecnología
        return "otros", "Otros", 15
    return None


def fetch_tech(previous, log):
    deals = {d["id"]: d for d in previous or []}
    for url in TECH_FEEDS:
        try:
            for it in _items(url):
                t = it["title"]
                if not it["link"]:
                    continue
                code, until = find_code(it.get("desc"), it["date"])
                price, old = _prices(t)
                promo = store_promo(t, price, bool(code))
                if promo:
                    cat = ("cupones", "Códigos de tienda", 16)
                    if not until:          # fecha dicha en el título: "Valid thru 11/30", "Ends December 4, 2026"
                        until = promo_until(t, it["date"])
                else:
                    cat = tech_category(t, bool(code))
                if not cat:
                    continue
                did = "t" + hashlib.md5(it["link"].encode()).hexdigest()[:11]
                prev = deals.get(did) or {}
                d = {"id": did, "title": t, "price": price, "old_price": old, "store": _store(t),
                     "url": it["link"], "image": it["image"] or prev.get("image"),
                     "posted": it["date"].isoformat(timespec="seconds"),
                     "cat": cat[0], "cat_label": cat[1], "prio": cat[2], "refurb": bool(IS_REFURB.search(t))}
                if code or promo:
                    d["code"], d["code_until"], d["promo"] = code, until, promo
                for k in ("store_url", "checked_at", "expired", "real_price", "real_old", "store"):
                    if k in prev and prev[k]:
                        d[k] = prev[k]
                deals[did] = d
        except Exception as e:
            log(f"  tecnología: fuente falló ({e.__class__.__name__})")
        time.sleep(0.5)
    for d in deals.values():   # precios mal leídos antes (ej. "1" de "1,299"): volver a revisar
        if d.get("real_price") is not None and d["real_price"] < 5:
            d.pop("real_price", None); d.pop("real_old", None); d.pop("checked_at", None)
        cat = tech_category(d["title"], bool(d.get("code")))           # reclasificar con las reglas nuevas
        if d.get("promo"):
            cat = ("cupones", "Códigos de tienda", 16)
        if cat:
            d["cat"], d["cat_label"], d["prio"] = cat
        else:
            d["expired"] = True
    cutoff = _now() - datetime.timedelta(days=TECH_KEEP_DAYS)
    fresh = [d for d in deals.values() if datetime.datetime.fromisoformat(d["posted"]) >= cutoff]
    # abrir la página de las que aún no tienen link directo (las más nuevas primero) o que hace 6 h no se miran
    lookups = 0
    order = sorted(fresh, key=lambda d: d.get("posted") or "", reverse=True)     # lo más nuevo primero
    order.sort(key=lambda d: bool(d.get("checked_at")))                           # y antes las nunca revisadas
    for d in order:
        if lookups >= TECH_LOOKUPS:
            break
        if d.get("expired"):
            continue
        if d.get("checked_at"):
            try:
                horas = CODE_RECHECK_H if (d.get("code") or d.get("promo")) else RECHECK_H
                if _now() - datetime.datetime.fromisoformat(d["checked_at"]) < datetime.timedelta(hours=horas):
                    continue
            except ValueError:
                pass
        lookups += 1
        img, store_url, store, click, info = _deal_page(d["url"])
        d["checked_at"] = _now().isoformat(timespec="seconds")
        if info.get("expired"):
            d["expired"] = True
        if info.get("price"):
            d["real_price"] = info["price"]
            d["real_old"] = info["list"] if info.get("list", 0) > info["price"] else None
        if img and not real_image(d.get("image")):
            d["image"] = img
        if store:
            d["store"] = store
        link = store_url or click
        if link and is_direct(link):
            d["store_url"] = link
        time.sleep(1)
    out, seen = [], set()
    for d in fresh:
        if d.get("real_price"):
            d["price"], d["old_price"] = d["real_price"], d.get("real_old")
        key = re.sub(r"[^a-z0-9]+", " ", clean_name(d["title"]).lower()).strip()[:60]
        es_promo = bool(d.get("promo"))     # las promos de tienda no llevan precio y pueden no tener foto
        if not es_promo and (not real_image(d.get("image")) or d.get("price") is None):
            continue
        if es_promo:
            d["price"] = d["old_price"] = None
            d["image"] = real_image(d.get("image"))
        if (d.get("expired") or code_expired(d) or not d.get("store_url")
                or key in seen or BAD_STORE.search(d.get("store") or "")):
            continue
        seen.add(key)
        out.append(d)
    # tecnología arriba (por tipo), hogar abajo; dentro de cada grupo, lo más nuevo primero
    out.sort(key=lambda d: d["posted"], reverse=True)
    out.sort(key=lambda d: 0 if d["prio"] < 20 else 1)
    keep = sorted(fresh, key=lambda d: d["posted"], reverse=True)[:TECH_MAX * 2]
    log(f"tecnología y hogar: {len(out)} ofertas listas ({lookups} páginas revisadas)")
    for d in out:   # nunca mostrar "Slickdeals" como tienda
        if not d.get("store") or d["store"] == "Slickdeals":
            d["store"] = store_from_url(d["store_url"]) or "Tienda"
    app = [{"id": d["id"], "title": clean_name(d["title"]), "price": d["price"], "old_price": d.get("old_price"),
            "store": d["store"], "store_url": d["store_url"], "url": d["store_url"],
            "image": d["image"], "posted": d["posted"], "kind": "tech", "section": "home" if d["prio"] >= 20 else "tech",
            "cat": d["cat"], "cat_label": d["cat_label"], "refurb": d.get("refurb", False),
            "glitch": d["price"] is not None and (bool(GLITCH_RE.search(d["title"]))
                                                  or (d["price"] >= 1 and _disc(d) >= GLITCH_PCT)),
            "code": d.get("code"), "code_until": d.get("code_until"), "promo": d.get("promo"),
            "offers": [{"store": d["store"], "price": d["price"], "url": d["store_url"]}] if d["price"] is not None else []}
           for d in out[:TECH_MAX]]
    return keep, app
