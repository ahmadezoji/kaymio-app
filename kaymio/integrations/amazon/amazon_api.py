import os
import re
import requests
from typing import Any, Dict, List, Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

# ============ CONFIGURATION =============

CANOPY_API_KEY = os.getenv("CANOPY_API_KEY")
CANOPY_REST_ENDPOINT = "https://rest.canopyapi.co/api/amazon/product"
CANOPY_SEARCH_ENDPOINT = "https://rest.canopyapi.co/api/amazon/search"


STORE_ID = os.getenv("AMAZON_ASSOCIATE_TAG", "kaymio03-20")


# ============ HELPERS =============

def extract_asin(amazon_url: str) -> str:
    """
    Extract ASIN from common Amazon product URL forms.
    """
    raw = (amazon_url or "").strip()
    if re.fullmatch(r"[A-Za-z0-9]{10}", raw):
        return raw.upper()
    # Many possible forms: /dp/ASIN, /gp/product/ASIN, /product/ASIN, etc.
    m = re.search(r"/dp/([A-Z0-9]{10})", amazon_url, re.IGNORECASE)
    if m:
        return m.group(1).upper()
    # fallback: maybe “/gp/product/ASIN”
    m2 = re.search(r"/gp/product/([A-Z0-9]{10})", amazon_url, re.IGNORECASE)
    if m2:
        return m2.group(1).upper()
    m3 = re.search(r"/product/([A-Z0-9]{10})", amazon_url, re.IGNORECASE)
    if m3:
        return m3.group(1).upper()
    raise ValueError(f"Could not extract ASIN from URL: {amazon_url}")


def build_affiliate_link(asin: str) -> str:
    return f"https://www.amazon.com/dp/{asin}?tag={STORE_ID}"


def with_current_store_tag(url: str) -> str:
    """Replace the ``tag=`` of an Amazon link with the current store id.

    Links saved before the store id changed keep earning for the current account.
    Non-Amazon links (and amzn.to short links, which carry no visible tag) are
    returned unchanged.
    """
    parts = urlsplit(url or "")
    host = parts.netloc.lower()
    if not STORE_ID or "amazon." not in host:
        return url
    query = [(key, STORE_ID if key == "tag" else value) for key, value in parse_qsl(parts.query, keep_blank_values=True)]
    if not any(key == "tag" for key, _ in query):
        query.append(("tag", STORE_ID))
    return urlunsplit(parts._replace(query=urlencode(query)))


# ============ CANOPY API =============

def _extract_canopy_product_payload(payload: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    if not isinstance(payload, dict):
        return None
    data_block = payload.get("data")
    if isinstance(data_block, dict):
        amazon_product = data_block.get("amazonProduct")
        if isinstance(amazon_product, dict):
            return amazon_product
    if isinstance(payload.get("amazonProduct"), dict):
        return payload["amazonProduct"]
    if any(key in payload for key in ("title", "imageUrls", "images", "price", "categories", "featureBullets")):
        return payload
    return None


def _normalize_canopy_marketplace(domain: str) -> str:
    raw = (domain or "").strip().lower()
    if not raw:
        return "US"
    market_aliases = {
        "com": "US",
        "us": "US",
        "co.uk": "UK",
        "uk": "UK",
        "com.tr": "TR",
        "tr": "TR",
        "de": "DE",
        "fr": "FR",
        "it": "IT",
        "es": "ES",
        "ca": "CA",
        "com.mx": "MX",
        "mx": "MX",
        "com.br": "BR",
        "br": "BR",
        "co.jp": "JP",
        "jp": "JP",
        "nl": "NL",
        "pl": "PL",
        "se": "SE",
        "ae": "AE",
        "sa": "SA",
        "sg": "SG",
        "com.au": "AU",
        "au": "AU",
    }
    if raw in market_aliases:
        return market_aliases[raw]
    suffix = raw.split(".")[-1].upper()
    return market_aliases.get(suffix.lower(), suffix or "US")


def fetch_product_from_canopy(
    asin: str,
    ship_to_country: str = "US",
    *,
    product_url: str = "",
) -> dict:
    headers = {
        "API-KEY": CANOPY_API_KEY,
        "Content-Type": "application/json"
    }
    marketplace = _normalize_canopy_marketplace(ship_to_country)
    params = {
        "domain": marketplace,
    }
    if product_url:
        params["url"] = product_url
    else:
        params["asin"] = asin
    resp = requests.get(CANOPY_REST_ENDPOINT, headers=headers, params=params)
    if resp.status_code != 200:
        raise Exception(f"Canopy API error: {resp.status_code} / {resp.text}")
    payload = resp.json()

    product_data = _extract_canopy_product_payload(payload)
    if not isinstance(product_data, dict):
        raise ValueError(
            f"Canopy returned no product data for ASIN {asin} on marketplace {marketplace}."
        )

    title = product_data.get("title") or ""
    image_urls = product_data.get("imageUrls") or product_data.get("images") or []
    if isinstance(image_urls, str):
        image_urls = [image_urls]
    category = None
    categories = product_data.get("categories")
    if categories and isinstance(categories, list) and categories:
        last_category = categories[-1]
        category = last_category.get("name") if isinstance(last_category, dict) else str(last_category)
    description = None
    feature_bullets = product_data.get("featureBullets")
    if feature_bullets and isinstance(feature_bullets, list) and feature_bullets:
        description = feature_bullets[0]
    price = None
    price_obj = product_data.get("price")
    if price_obj and isinstance(price_obj, dict):
        price = (
            price_obj.get("display")
            or price_obj.get("displayAmount")
            or price_obj.get("value")
        )
    original_link = product_data.get("url") or product_data.get("productUrl") or product_url or ""
    # Fallbacks
    if not description:
        description = product_data.get("subtitle") or ""
    if not price:
        price = ""
    if not title and not image_urls and not description:
        raise ValueError(
            f"Canopy returned an incomplete product payload for ASIN {asin} on marketplace {marketplace}."
        )

    return {
        "title": title,
        "image_urls": image_urls,
        "category": category,
        "original_link": original_link,
        "description": description,
        "price": price
    }


def search_amazon_products(
    search_term: str,
    ship_to_country: str = "US",
    limit: int = 5,
) -> List[Dict[str, Any]]:
    """Search Amazon (via Canopy) for products matching a keyword/theme.

    Used to auto-curate a collection from a name/description instead of a
    single known ASIN. Returns normalized dicts with asin/title/image_url/
    product_url/price/affiliate_link.
    """
    headers = {"API-KEY": CANOPY_API_KEY}
    marketplace = _normalize_canopy_marketplace(ship_to_country)
    # Ask Canopy for a few extra results so de-duping repeated ASINs (seen in
    # practice) still leaves enough distinct products to fill `limit`.
    params = {"searchTerm": search_term, "domain": marketplace, "limit": max(limit * 2, 10)}
    resp = requests.get(CANOPY_SEARCH_ENDPOINT, headers=headers, params=params, timeout=20)
    if resp.status_code != 200:
        raise Exception(f"Canopy search API error: {resp.status_code} / {resp.text}")
    payload = resp.json()

    results = (
        ((payload.get("data") or {}).get("amazonProductSearchResults") or {})
        .get("productResults", {})
        .get("results", [])
    ) or []

    products: List[Dict[str, Any]] = []
    seen_asins = set()
    for item in results:
        asin = item.get("asin")
        if not asin or asin in seen_asins:
            continue
        seen_asins.add(asin)
        price = (item.get("price") or {}).get("display") or ""
        products.append({
            "asin": asin,
            "title": item.get("title") or "",
            "image_url": item.get("mainImageUrl") or "",
            "product_url": item.get("url") or "",
            "price": price,
            "affiliate_link": build_affiliate_link(asin),
        })
        if len(products) >= limit:
            break
    return products


def fetch_amazon_product_details(asin: str,ship_to_country:str) -> dict:
    """
    Entire flow: URL -> ASIN -> affiliate link -> fetch metadata -> Pinterest Pin.
    """
    # asin = extract_asin(amazon_url)
    affiliate_url = build_affiliate_link(asin)
    meta = fetch_product_from_canopy(asin, ship_to_country)
    return {
        "affiliate_url": affiliate_url,
        **meta
    }
