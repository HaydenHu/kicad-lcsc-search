"""Data access layer for LCSC (立创商城) and EasyEDA (立创 EDA) component libraries.

All endpoints used here are the public, key-free endpoints also used by
easyeda2kicad.  No LCSC API key / login is required for searching, previewing
or downloading symbol/footprint/3D data.

Search sources:
  * "lcsc"     - 立创商城 / JLCPCB SMT parts (stock, price, basic/extended)
  * "easyeda"  - 立创 EDA 器件库 (system library, including community parts)

Both sources are normalised into :class:`PartInfo` whose ``lcsc`` field is a
C-number (e.g. ``C25804``).  Symbol/footprint/3D data is always resolved
through the EasyEDA component API keyed by that C-number (or by UUID for
community-only parts).
"""

from __future__ import annotations

import gzip
import logging
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from easyeda2kicad.easyeda.easyeda_api import EasyedaApi
from easyeda2kicad.easyeda.easyeda_importer import (
    Easyeda3dModelImporter,
    EasyedaFootprintImporter,
)
from easyeda2kicad.easyeda.easyeda_svg_renderer import (
    render_footprint_svg,
    render_symbol_svg,
)

from lcsc_i18n import is_chinese, T
from preview3d import PadGeometry

SOURCE_LCSC = "lcsc"
SOURCE_EASYEDA = "easyeda"

EASYEDA_SEARCH_URLS = (
    "https://lceda.cn/api/components/search",
    "https://easyeda.com/api/components/search",
)
EASYEDA_COMPONENT_URL = "https://easyeda.com/api/components/{uuid}"
SVG_URLS = (
    "https://lceda.cn/api/products/{lcsc_id}/svgs",
    "https://easyeda.com/api/products/{lcsc_id}/svgs",
)
JLCPCB_SEARCH_PATH = (
    "/api/overseas-pcb-order/v1/shoppingCart/smtGood/selectSmtComponentList"
)
# jlcpcb.com is occasionally unreachable from mainland China (TLS handshake
# timeouts / 502 through proxies), and each failed host costs a full 20 s
# connect timeout.  cart.jlcpcb.com serves the same public endpoint and stays
# reachable, so try it first and keep jlcpcb.com only as a fallback.
JLCPCB_SEARCH_HOSTS = (
    "https://cart.jlcpcb.com",
    "https://jlcpcb.com",
)
# 立创商城中文站搜索 JSON 接口（人民币价格与国内库存）。搜索页本身现在会
# 跳转到登录页，但这个 POST 接口仍然可以匿名访问。
SZLCSC_SEARCH_API = "https://so.szlcsc.com/query/product"

# An arbitrary (but stable) anonymous browser identifier expected by the
# EasyEDA component search endpoint.
SEARCH_UID = "0819f05c4eef4c71ace90d822a990e87"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)


@dataclass
class PartInfo:
    lcsc: str = ""
    uuid: str = ""
    name: str = ""
    model: str = ""
    brand: str = ""
    package: str = ""
    category: str = ""
    stock: int = 0
    price: str = ""
    price_tiers: list[dict[str, Any]] = field(default_factory=list)
    price_currency: str = "CNY"
    pack_qty: int = 0
    part_type: str = ""
    datasheet: str = ""
    url: str = ""
    description: str = ""
    image_url: str = ""
    thumb_url: str = ""
    source: str = SOURCE_LCSC
    component_id: str = ""
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def key(self) -> str:
        return self.lcsc or self.uuid

    @property
    def cn_page_url(self) -> str:
        """立创商城中文站商品页（componentId 直达）。无 ID 时返回空。"""
        if self.component_id:
            return f"https://item.szlcsc.com/{self.component_id}.html"
        return ""

    @property
    def intl_page_url(self) -> str:
        """LCSC English / international product page."""
        return f"https://www.lcsc.com/product-detail/{self.lcsc}.html" if self.lcsc else ""

    def shop_url(self, chinese: bool | None = None) -> str:
        """Product page in the site matching the active language."""
        if chinese is None:
            chinese = is_chinese()
        if chinese:
            return self.cn_page_url or self.url or self.intl_page_url
        url = (self.url or "").strip()
        if url and "szlcsc.com" not in url:
            return url
        return self.intl_page_url or url or self.cn_page_url

    @property
    def datasheet_url(self) -> str:
        """Normalised datasheet link from the search result, ready to open."""
        raw = (self.datasheet or "").strip()
        if not raw:
            return ""
        if raw.startswith("//"):
            return "https:" + raw
        if raw.startswith("/"):
            return "https://www.lcsc.com" + raw
        if raw.lower().startswith(("http://", "https://")):
            return raw
        return ""

    @property
    def display_name(self) -> str:
        return self.model or self.name or self.lcsc or self.uuid


class LcscApiError(RuntimeError):
    pass


class LcscApi:
    """Thread-safe-ish wrapper around the public LCSC / EasyEDA endpoints.

    Network calls are cheap to cache: EasyEDA applies per-IP rate limits, so a
    small in-memory cache plus a minimum interval between requests avoids 403s
    while browsing results.
    """

    def __init__(self, cache_dir: str | None = None):
        self._api = EasyedaApi(use_cache=False)
        self._api.headers["User-Agent"] = BROWSER_UA
        self._lock = threading.RLock()
        self._last_request = 0.0
        self._min_interval = 0.35
        self._cad_cache: dict[str, dict[str, Any]] = {}
        self._svg_cache: dict[str, dict[str, str]] = {}
        self._3d_cache: dict[str, str | None] = {}
        self._pad_cache: dict[
            str,
            tuple[
                list[PadGeometry],
                tuple[float, float, float],
                tuple[float, float, float],
            ],
        ] = {}
        self._objs_svg_cache: dict[str, dict[str, str]] = {}
        self._page_image_cache: dict[str, str | None] = {}
        self._page_html_cache: dict[str, str] = {}
        self._datasheet_cache: dict[str, str] = {}
        self.cache_dir = cache_dir
        if cache_dir:
            os.makedirs(cache_dir, exist_ok=True)

    # ------------------------------------------------------------------
    # Low-level helpers
    # ------------------------------------------------------------------

    def _throttle(self) -> None:
        with self._lock:
            delay = self._min_interval - (time.monotonic() - self._last_request)
            if delay > 0:
                time.sleep(delay)
            self._last_request = time.monotonic()

    @staticmethod
    def _decode(raw: bytes) -> str:
        if raw[:2] == b"\x1f\x8b":
            return gzip.decompress(raw).decode("utf-8", errors="replace")
        return raw.decode("utf-8", errors="replace")

    def _request_json(
        self, url: str, data: bytes | None = None, headers: dict[str, str] | None = None,
        referer: str = "https://lceda.cn/editor", origin: str = "https://lceda.cn",
        retries: int = 2,
    ) -> dict[str, Any]:
        hdrs = {
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "Accept-Encoding": "gzip, deflate",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
            "User-Agent": BROWSER_UA,
            "Referer": referer,
            "Origin": origin,
            "X-Requested-With": "XMLHttpRequest",
        }
        if data is not None:
            hdrs["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        if headers:
            hdrs.update(headers)
        last_err: Exception | None = None
        for attempt in range(retries + 1):
            self._throttle()
            try:
                req = urllib.request.Request(url, data=data, headers=hdrs)
                with urllib.request.urlopen(req, timeout=20) as resp:
                    return json.loads(self._decode(resp.read()))
            except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError) as exc:
                last_err = exc
                if attempt < retries:
                    time.sleep(0.8 * (attempt + 1))
        raise LcscApiError(T("请求失败 ({host}): {err}").format(url=url, host=url.split('/')[2], err=last_err))

    def _disk_get(self, name: str) -> str | None:
        if not self.cache_dir:
            return None
        path = os.path.join(self.cache_dir, name)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                return fh.read()
        except OSError:
            return None

    def _disk_put(self, name: str, text: str) -> None:
        if not self.cache_dir:
            return
        try:
            path = os.path.join(self.cache_dir, name)
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(text)
            os.replace(tmp, path)
        except OSError:
            pass

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    @staticmethod
    def _price_tiers(
        entries: Any, start_key: str, end_key: str, price_key: str = "productPrice"
    ) -> list[dict[str, Any]]:
        """Normalise a vendor price list to sorted ``{start, end, price}`` tiers."""
        tiers: list[dict[str, Any]] = []
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            value = entry.get(price_key)
            if value is None:
                continue
            try:
                start = int(float(entry.get(start_key) or 0))
                end_raw = entry.get(end_key)
                end = int(float(end_raw)) if end_raw not in (None, "") else None
                if end is not None and end < 0:
                    end = None  # -1 means "and above"
                tiers.append({"start": start, "end": end, "price": float(value)})
            except (TypeError, ValueError):
                continue
        tiers.sort(key=lambda tier: tier["start"])
        return tiers

    def _search_szlcsc_raw(
        self, keyword: str, page: int, page_size: int
    ) -> dict[str, Any]:
        """Query the 立创商城 search JSON API (CNY prices, mainland stock).

        The public search page now redirects anonymous visitors to the login
        page, but its underlying JSON endpoint still answers POST requests.  It
        returns ``productRecordList`` entries with ``productPriceList`` (CNY),
        domestic stock and the numeric ID used by ``item.szlcsc.com/<id>.html``.
        """
        payload = json.dumps({
            "keyword": keyword,
            "currentPage": page,
            "pageSize": page_size,
        }).encode("utf-8")
        data = self._request_json(
            SZLCSC_SEARCH_API,
            data=payload,
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json, text/plain, */*",
            },
            referer="https://so.szlcsc.com/global.html?k=" + urllib.parse.quote(keyword),
            origin="https://so.szlcsc.com",
            retries=0,
        )
        if str(data.get("code")) != "200":
            raise LcscApiError(T("立创商城中文站搜索页不可用"))
        result = data.get("result")
        if not isinstance(result, dict):
            raise LcscApiError(T("立创商城中文站搜索数据解析失败"))
        search_result = result.get("searchResult")
        if not isinstance(search_result, dict):
            search_result = result
        records = search_result.get("productRecordList") or []
        results: list[dict[str, Any]] = []
        for rec in records:
            if not isinstance(rec, dict):
                continue
            pv = rec.get("productVO")
            if not isinstance(pv, dict):
                pv = rec
            lcsc = str(pv.get("productCode") or "").strip()
            if not lcsc:
                continue
            component_id = str(pv.get("productId") or "")
            prices = pv.get("productPriceList") or []
            price = prices[0].get("productPrice") if prices else None
            currency = "CNY"
            tier_source = prices
            if price is None:
                rmb_prices = pv.get("productHkRmbPriceList") or []
                if rmb_prices:
                    price = rmb_prices[0].get("productPrice")
                    tier_source = rmb_prices
            if price is None:
                usd_prices = pv.get("productHkDollerPriceList") or []
                if usd_prices:
                    price = usd_prices[0].get("productPrice")
                    currency = "USD"
                    tier_source = usd_prices
            price_tiers = self._price_tiers(
                tier_source, "startPurchasedNumber", "endPurchasedNumber"
            )
            pack_raw = (
                pv.get("productMinEncapsulationNumber") or pv.get("minWholeNumber")
                or pv.get("encapsulationNumber") or pv.get("spNumber") or 0
            )
            try:
                pack_qty = int(float(pack_raw))
            except (TypeError, ValueError):
                pack_qty = 0
            image = pv.get("bigImageUrl") or pv.get("breviaryImageUrl") or ""
            thumb = pv.get("breviaryImageUrl") or image
            param_map = pv.get("paramLinkedMap")
            if not isinstance(param_map, dict):
                param_map = {}
            attributes = [
                {"name": str(name), "value": str(value)}
                for name, value in param_map.items()
                if value not in (None, "")
            ]
            results.append({
                "lcsc": lcsc,
                "component_id": component_id,
                "name": pv.get("productName") or pv.get("productModel") or "",
                "model": pv.get("productModel") or "",
                "brand": pv.get("productGradePlateName") or pv.get("lightBrandName") or "",
                "package": pv.get("encapsulationModel") or "",
                "category": pv.get("productType") or "",
                "stock": (rec.get("totalStockNumber") or pv.get("totalStockNumber")
                          or pv.get("stockNumber") or pv.get("validStockNumber") or 0),
                "type": str(rec.get("smtLabel") or ""),
                "price": price,
                "price_currency": currency,
                "price_tiers": price_tiers,
                "pack_qty": pack_qty,
                "description": (pv.get("remark") or pv.get("lightProductIntro")
                                or pv.get("remarkPrefix") or ""),
                "url": f"https://item.szlcsc.com/{component_id}.html" if component_id else "",
                "datasheet": "",
                "attributes": attributes,
                "image_url": image,
                "thumb_url": thumb,
            })
        total = int(search_result.get("totalCount") or result.get("totalCount") or len(results))
        return {"total": total, "results": results}
    def _search_lcsc_raw(
        self, keyword: str, page: int, page_size: int
    ) -> dict[str, Any]:
        """Query the JLCPCB SMT catalog directly so we also get product photos.

        Uses the same public endpoint as easyeda2kicad, but preserves the
        ``image_url`` fields that easyeda2kicad drops from its normalised result.
        """
        payload = json.dumps({
            "keyword": keyword,
            "currentPage": page,
            "pageSize": page_size,
        }).encode("utf-8")
        hdrs = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/plain, */*",
            "Origin": "https://jlcpcb.com",
            "Referer": "https://jlcpcb.com/parts",
        }
        raw: dict[str, Any] | None = None
        last_error: Exception | None = None
        for host in JLCPCB_SEARCH_HOSTS:
            try:
                raw = self._request_json(
                    host + JLCPCB_SEARCH_PATH, data=payload, headers=hdrs,
                    referer="https://jlcpcb.com/parts", origin="https://jlcpcb.com", retries=0,
                )
                break
            except LcscApiError as exc:
                last_error = exc
                logging.warning("JLCPCB search via %s failed: %s", host, exc)
        if raw is None:
            raise LcscApiError(T("立创商城搜索失败（所有节点均不可用）: {err}").format(err=last_error))
        page_info = (raw.get("data") or {}).get("componentPageInfo") or {}
        results: list[dict[str, Any]] = []
        for item in page_info.get("list") or []:
            prices = item.get("componentPrices") or []
            price_tiers = self._price_tiers(prices, "startNumber", "endNumber")
            pack_raw = (
                item.get("encapsulationNumber") or item.get("minEncapsulationNumber")
                or item.get("preMinPurchaseNum") or 0
            )
            try:
                pack_qty = int(float(pack_raw))
            except (TypeError, ValueError):
                pack_qty = 0
            # Signed OSS URLs expire quickly.  The big image (900x900) is for
            # the detail preview; the small one (96x96) is for list thumbnails.
            big = (
                item.get("productBigImageAccessIdUrl")
                or item.get("componentImageUrl")
                or ""
            )
            small = item.get("minImageAccessIdUrl") or ""
            if not big or not small:
                for entry in item.get("imageList") or []:
                    if isinstance(entry, dict):
                        big = big or entry.get("productBigImage") or ""
                        small = small or entry.get("productImage") or ""
            image = big or small
            results.append({
                "lcsc": item.get("componentCode", ""),
                "component_id": str(item.get("componentId") or ""),
                "name": item.get("componentName", ""),
                "model": item.get("componentModelEn", ""),
                "brand": item.get("componentBrandEn", ""),
                "package": item.get("componentSpecificationEn", ""),
                "category": item.get("componentTypeEn", ""),
                "stock": item.get("stockCount", 0),
                "type": "Basic"
                if item.get("componentLibraryType") == "base" else "Extended",
                "price": prices[0].get("productPrice") if prices else None,
                # JLCPCB overseas API quotes in USD; never display it as CNY.
                "price_currency": "USD",
                "price_tiers": price_tiers,
                "pack_qty": pack_qty,
                "description": item.get("describe", ""),
                "url": item.get("lcscGoodsUrl", ""),
                "datasheet": item.get("dataManualUrl", ""),
                "attributes": [
                    {"name": a.get("attribute_name_en", ""),
                     "value": a["attribute_value_name"]}
                    for a in (item.get("attributes") or [])
                    if a.get("attribute_value_name")
                    and a["attribute_value_name"] != "-"
                ],
                "image_url": str(image or ""),
                "thumb_url": str(small or image or ""),
            })
        return {"total": int(page_info.get("total") or 0), "results": results}

    def search_lcsc(
        self, keyword: str, page: int = 1, page_size: int = 20,
        chinese: bool | None = None,
    ) -> tuple[list[PartInfo], int]:
        """Search LCSC with the site and currency matching the active language.

        * Chinese -> 立创商城中国站 (CNY, ¥) first, falling back to the
          JLCPCB/LCSC English API (USD, $) when the China site is unavailable.
        * Any other language -> English/overseas JLCPCB API (USD, $) first.
        """
        kw = keyword.strip()
        if not kw:
            return [], 0
        if chinese is None:
            chinese = is_chinese()
        raw: dict[str, Any] | None = None
        if chinese:
            try:
                raw = self._search_szlcsc_raw(kw, page, page_size)
            except Exception as exc:
                logging.warning("SZLCSC search failed, falling back to JLCPCB API: %s", exc)
            if raw is None or not raw.get("results"):
                try:
                    raw = self._search_lcsc_raw(kw, page, page_size)
                except Exception:
                    self._throttle()
                    raw = self._api.search_jlcpcb_components(kw, page=page, page_size=page_size)
        else:
            # English site: JLCPCB/LCSC overseas API returns USD prices and
            # English part metadata.
            try:
                raw = self._search_lcsc_raw(kw, page, page_size)
            except Exception as exc:
                logging.warning("JLCPCB English search failed, trying fallbacks: %s", exc)
            if raw is None or not raw.get("results"):
                self._throttle()
                try:
                    raw = self._api.search_jlcpcb_components(
                        kw, page=page, page_size=page_size
                    )
                except Exception:
                    raw = None
            if raw is None or not raw.get("results"):
                # Last resort when every English endpoint is unreachable: the
                # China site (prices are kept in their real CNY currency).
                try:
                    raw = self._search_szlcsc_raw(kw, page, page_size)
                except Exception:
                    raw = {"total": 0, "results": []}
        parts: list[PartInfo] = []
        for item in raw.get("results") or []:
            lcsc = str(item.get("lcsc") or "").strip()
            if not lcsc:
                continue
            price = item.get("price")
            symbol = "¥" if item.get("price_currency") == "CNY" else "$"
            parts.append(PartInfo(
                lcsc=lcsc,
                name=str(item.get("name") or ""),
                model=str(item.get("model") or ""),
                brand=str(item.get("brand") or ""),
                package=str(item.get("package") or ""),
                category=str(item.get("category") or ""),
                stock=int(item.get("stock") or 0),
                price=(symbol + str(price)) if price is not None else "",
                price_tiers=list(item.get("price_tiers") or []),
                price_currency=str(item.get("price_currency") or "CNY"),
                pack_qty=int(item.get("pack_qty") or 0),
                part_type=str(item.get("type") or ""),
                datasheet=str(item.get("datasheet") or ""),
                url=str(item.get("url") or ""),
                description=str(item.get("description") or ""),
                image_url=str(item.get("image_url") or ""),
                thumb_url=str(item.get("thumb_url") or item.get("image_url") or ""),
                source=SOURCE_LCSC,
                component_id=str(item.get("component_id") or ""),
                extra={"attributes": item.get("attributes") or []},
            ))
        return parts, int(raw.get("total") or 0)

    @staticmethod
    def _image_key(part: PartInfo) -> str:
        return "".join(c for c in part.key if c.isalnum() or c in "-_")

    @staticmethod
    def _valid_image_bytes(data: bytes) -> bool:
        return data[:2] == b"\xff\xd8" or data[:8] == b"\x89PNG\r\n\x1a\n"

    def _image_cache_paths(self, part: PartInfo) -> list[str]:
        """Every disk-cache location for a part's product photo.

        The list thumbnail and the detail preview display the SAME source image,
        so they must share one cache file.  Legacy ``_big``/``_thumb`` files are
        still read for backwards compatibility, but new writes always go to the
        single shared path returned by ``_image_cache_path``.
        """
        safe_key = self._image_key(part)
        if not safe_key or not self.cache_dir:
            return []
        images_dir = os.path.join(self.cache_dir, "images")
        return [
            os.path.join(images_dir, safe_key + ".jpg"),
            os.path.join(images_dir, safe_key + "_big.jpg"),
            os.path.join(images_dir, safe_key + "_thumb.jpg"),
        ]

    def _image_cache_path(self, part: PartInfo, thumbnail: bool = False) -> str | None:
        """Single write path for a part's product photo (size-independent)."""
        paths = self._image_cache_paths(part)
        return paths[0] if paths else None

    def get_cached_image_bytes(self, part: PartInfo, thumbnail: bool = False) -> bytes | None:
        """Read a cached product photo without touching the network.

        The shared cache is checked first, then the legacy per-size files.
        Because the preview and the list thumbnail read from the same files,
        any photo visible in the preview is guaranteed to be available for the
        list as well.
        """
        for path in self._image_cache_paths(part):
            try:
                with open(path, "rb") as fh:
                    data = fh.read()
                if self._valid_image_bytes(data):
                    return data
            except OSError:
                continue
        return None

    def _fetch_html(self, url: str, timeout: int = 12) -> str:
        """Fetch and cache a product page as text (empty string on failure)."""
        if url in self._page_html_cache:
            return self._page_html_cache[url]
        html = ""
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml",
                "Accept-Language": "zh-CN,zh;q=0.9",
            })
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            html = raw.decode("utf-8", "replace")
        except Exception:
            html = ""
        # 不要把空响应（例如 WAF 挑战/超时）永久缓存，便于下次重试恢复
        if html:
            self._page_html_cache[url] = html
        return html

    def get_datasheet_url(self, part: PartInfo) -> str:
        """Resolve a datasheet PDF link for *part*.

        The search API usually supplies ``dataManualUrl``.  When it does not
        (some extended parts and all EasyEDA-only parts), the 立创商城 product
        page embeds the datasheet in a ``pdf_property`` JSON block.  Scraping
        that block keeps the "数据手册" button useful for those parts too.
        """
        key = part.key
        if key in self._datasheet_cache:
            return self._datasheet_cache[key]
        url = part.datasheet_url
        if not url and part.lcsc:
            # Product page in the language-matching site first; fall back to
            # the other market when the datasheet block is missing there.
            if is_chinese():
                pages = [part.cn_page_url, part.intl_page_url, part.url]
            else:
                pages = [part.shop_url(False), part.intl_page_url, part.cn_page_url]
            for page_url in pages:
                if not page_url or not page_url.lower().startswith(("http://", "https://")):
                    continue
                html = self._fetch_html(page_url)
                marker = re.search(r'"fileType"\s*:\s*"pdf_property"', html)
                if not marker:
                    continue
                # The nearest detailVOList before the marker belongs to the
                # datasheet entry; ignore certification/ROHS PDFs.
                start = html.rfind('"detailVOList"', 0, marker.start())
                if start < 0:
                    continue
                links = re.findall(
                    r'"(?:linkAddress|fileUrl)"\s*:\s*"([^"]+)"',
                    html[start:marker.start()],
                )
                if not links:
                    continue
                link = links[-1].strip()
                if link.startswith("//"):
                    url = "https:" + link
                elif link.startswith("/"):
                    url = "https://item.szlcsc.com" + link
                elif link.lower().startswith(("http://", "https://")):
                    url = link
                if url:
                    break
        self._datasheet_cache[key] = url
        return url

    def _product_page_image_url(self, code: str) -> str | None:
        """Recover a product photo URL from the LCSC product page HTML.

        The search API omits image URLs for many parts.  The product page,
        however, embeds a permanent (unsigned) CDN link of the form
        ``.../images/lcsc/900x900/<date>_<brand>-<model>_<CODE>_front.jpg``.
        We match on the exact C code so "related products" photos are ignored.
        The result is cached in memory (and as None for parts with no photo).
        """
        if not code:
            return None
        if code in self._page_image_cache:
            return self._page_image_cache[code]
        url: str | None = None
        try:
            page_url = f"https://www.lcsc.com/product-detail/{code}.html"
            req = urllib.request.Request(page_url, headers={
                "User-Agent": BROWSER_UA,
                "Accept": "text/html,application/xhtml+xml",
            })
            with urllib.request.urlopen(req, timeout=12) as resp:
                raw = resp.read()
            if raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
            html = raw.decode("utf-8", "replace")
            m = re.search(
                r"https://assets\.lcsc\.com/images/lcsc/(?:96x96|900x900)/"
                r"[^\"\'<>\s]*?_" + re.escape(code) + r"_front\.jpg",
                html,
            )
            if m:
                url = m.group(0)
        except Exception:
            url = None
        self._page_image_cache[code] = url
        return url

    def get_part_image_bytes(self, part: PartInfo, thumbnail: bool = False) -> bytes | None:
        """Download (and disk-cache) a 立创商城 product photo.

        The list thumbnail and the detail preview show the SAME source image,
        so they share one URL priority and one cache file; ``thumbnail`` is kept
        only for API compatibility.  Every candidate URL is tried in turn, with
        a permanent product-page link as the last resort.  This guarantees an
        expired signed OSS thumbnail URL can never leave the list blank while
        the photo preview still works.
        """
        # Instant path: reuse the very same cache the photo preview reads.
        cached = self.get_cached_image_bytes(part)
        if cached:
            return cached

        urls: list[str] = []
        for url in (part.image_url, part.thumb_url):
            if url and url not in urls:
                urls.append(url)

        path = self._image_cache_path(part)

        def try_url(url: str) -> bytes | None:
            try:
                req = urllib.request.Request(url, headers={
                    "User-Agent": BROWSER_UA,
                    "Referer": "https://jlcpcb.com/",
                    "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
                })
                with urllib.request.urlopen(req, timeout=15) as resp:
                    data = resp.read()
                if not self._valid_image_bytes(data):
                    return None
                if path and self.cache_dir:
                    try:
                        os.makedirs(os.path.dirname(path), exist_ok=True)
                        with open(path, "wb") as fh:
                            fh.write(data)
                    except OSError:
                        pass
                return data
            except Exception:
                return None

        for url in urls:
            data = try_url(url)
            if data:
                return data

        # Last resort: the product page embeds a permanent CDN link.  Fetch it
        # only after every signed URL failed, so a working image never costs an
        # extra (large, rate-limited) HTML request.
        if part.lcsc:
            page_url = self._product_page_image_url(part.lcsc)
            if page_url and page_url not in urls:
                data = try_url(page_url)
                if data:
                    return data
        return None

    def search_easyeda(self, keyword: str, page: int = 1, page_size: int = 20) -> tuple[list[PartInfo], int]:
        """Search 立创 EDA 器件库 (system library).  Returns (parts, total)."""
        kw = keyword.strip()
        if not kw:
            return [], 0
        form = urllib.parse.urlencode({
            "type": 3,
            "doctype[]": 2,
            "uid": SEARCH_UID,
            "returnListStyle": "classifyarr",
            "wd": kw,
            "version": "6.4.7",
        }).encode("utf-8")
        last_err: Exception | None = None
        for url in EASYEDA_SEARCH_URLS:
            host = url.split("/")[2]
            try:
                data = self._request_json(url, data=form, origin=f"https://{host}", referer=f"https://{host}/editor")
            except LcscApiError as exc:
                last_err = exc
                continue
            if not data.get("success"):
                last_err = LcscApiError(str(data.get("code") or data.get("message")))
                continue
            lists = ((data.get("result") or {}).get("lists") or {})
            parts: list[PartInfo] = []
            seen: set[str] = set()
            for group in ("lcsc", "easyeda"):
                for item in lists.get(group) or []:
                    if not isinstance(item, dict):
                        continue
                    uuid = str(item.get("uuid") or "")
                    head = ((item.get("dataStr") or {}).get("head") or {})
                    cpara = head.get("c_para") or {}
                    if not isinstance(cpara, dict):
                        cpara = {}
                    lcsc = str(cpara.get("Supplier Part") or "").strip()
                    if not lcsc and isinstance(item.get("lcsc"), dict):
                        lcsc = str(item["lcsc"].get("number") or "").strip()
                    key = lcsc or uuid
                    if not key or key in seen:
                        continue
                    seen.add(key)
                    parts.append(PartInfo(
                        lcsc=lcsc,
                        uuid=uuid,
                        name=str(item.get("title") or cpara.get("name") or ""),
                        model=str(cpara.get("Manufacturer Part") or item.get("title") or ""),
                        brand=str(cpara.get("Manufacturer") or ""),
                        package=str(cpara.get("package") or ""),
                        category=str(cpara.get("Contributor") or group),
                        part_type=str(cpara.get("JLCPCB Part Class") or group),
                        url=(f"https://lceda.cn/editor?uuid={uuid}" if not lcsc
                             else f"https://www.lcsc.com/product-detail/{lcsc}.html"),
                        source=SOURCE_EASYEDA,
                    ))
            # Simple client-side pagination over the flat list returned by EasyEDA
            start = (page - 1) * page_size
            return parts[start:start + page_size], len(parts)
        raise LcscApiError(T("立创 EDA 库搜索失败: {err}").format(err=last_err))

    # ------------------------------------------------------------------
    # CAD data / previews
    # ------------------------------------------------------------------

    def get_cad_data(self, part: PartInfo, retry_on_403: bool = True) -> dict[str, Any]:
        """Fetch EasyEDA CAD data (symbol + footprint + 3D model reference)."""
        key = part.key
        if key in self._cad_cache:
            return self._cad_cache[key]
        cached = self._disk_get(f"cad_{key}.json")
        if cached:
            try:
                data = json.loads(cached)
                if isinstance(data, dict) and data.get("dataStr"):
                    self._cad_cache[key] = data
                    return data
            except ValueError:
                pass

        data: dict[str, Any] = {}
        err: Exception | None = None
        if part.lcsc:
            try:
                self._throttle()
                data = self._api.get_cad_data_of_component(part.lcsc) or {}
            except Exception as exc:  # HTTPError 403 on rate limit
                err = exc
        if not data and part.uuid:
            try:
                raw = self._request_json(
                    EASYEDA_COMPONENT_URL.format(uuid=part.uuid),
                    referer="https://easyeda.com/editor",
                    origin="https://easyeda.com",
                    retries=1,
                )
                data = raw.get("result") or {}
            except Exception as exc:
                err = exc
        if not data or not data.get("dataStr"):
            # Retry once after a short pause when rate-limited
            if retry_on_403 and err:
                time.sleep(1.5)
                return self.get_cad_data(part, retry_on_403=False)
            raise LcscApiError(T("无法获取 {key} 的立创 EDA 元件数据: {err}").format(
                key=key, err=err or T("空响应")
            ))

        self._cad_cache[key] = data
        self._disk_put(f"cad_{key}.json", json.dumps(data, ensure_ascii=False))
        return data

    def get_preview_svgs(self, part: PartInfo) -> dict[str, str]:
        """Return ``{"symbol": svg, "footprint": svg}`` for preview."""
        key = part.key
        if key in self._svg_cache:
            return self._svg_cache[key]

        result: dict[str, str] = {"symbol": "", "footprint": ""}
        if part.lcsc:
            for url in SVG_URLS:
                try:
                    raw = self._request_json(
                        url.format(lcsc_id=part.lcsc),
                        referer="https://lceda.cn/",
                        origin="https://lceda.cn",
                        retries=0,
                    )
                    entries = raw.get("result") or []
                    if isinstance(entries, list) and entries:
                        symbol_units = [
                            e.get("svg", "") for e in entries[:-1] if isinstance(e, dict) and e.get("svg")
                        ]
                        # Show all symbol units (multi-unit parts have a separate power unit)
                        result["symbol"] = "".join(symbol_units)
                        result["footprint"] = entries[-1].get("svg", "") if isinstance(entries[-1], dict) else ""
                        if result["symbol"] or result["footprint"]:
                            break
                except Exception:
                    continue
        if not result["symbol"] or not result["footprint"]:
            # Local renderer fallback based on CAD data (works for community UUID parts too)
            try:
                cad = self.get_cad_data(part)
                if not result["symbol"]:
                    result["symbol"] = render_symbol_svg(cad) or ""
                if not result["footprint"]:
                    result["footprint"] = render_footprint_svg(cad) or ""
            except Exception:
                pass
        self._svg_cache[key] = result
        self._disk_put(f"svg_{key}.json", json.dumps(result, ensure_ascii=False))
        return result

    def get_3d_model_obj(self, part: PartInfo) -> str | None:
        """Return raw EasyEDA 3D OBJ text (with per-triangle material colours)."""
        key = part.key
        if key in self._3d_cache:
            return self._3d_cache[key]
        cached = self._disk_get(f"3d_{key}.obj")
        if cached:
            self._3d_cache[key] = cached
            return cached
        try:
            cad = self.get_cad_data(part)
            model = Easyeda3dModelImporter(
                easyeda_cp_cad_data=cad, download_raw_3d_model=False, api=self._api
            ).output
            uuid = getattr(model, "uuid", "") or ""
            if uuid:
                self._throttle()
                obj = self._api.get_raw_3d_model_obj(uuid)
                if obj:
                    self._3d_cache[key] = obj
                    self._disk_put(f"3d_{key}.obj", obj)
                    return obj
        except Exception:
            pass
        self._3d_cache[key] = None
        return None

    def has_3d_model(self, part: PartInfo) -> bool:
        """Return whether EasyEDA metadata references a downloadable 3D model.

        Only the cached CAD metadata is inspected; the OBJ geometry is not
        downloaded here, so the preview can first show a loading state and then
        display "no 3D model" immediately for parts without a model.
        """
        key = part.key
        if key in self._3d_cache:
            return bool(self._3d_cache[key])
        cad = self.get_cad_data(part)
        model = Easyeda3dModelImporter(
            easyeda_cp_cad_data=cad, download_raw_3d_model=False, api=self._api
        ).output
        return bool(model and getattr(model, "uuid", ""))

    def get_pad_geometry(
        self, part: PartInfo
    ) -> tuple[
        list[PadGeometry],
        tuple[float, float, float],
        tuple[float, float, float],
    ]:
        """Return footprint pads, 3D model offset and model rotation.

        Pads are in mm relative to the EasyEDA canvas origin; each carries its
        copper side: ``top`` (F.Cu), ``bottom`` (B.Cu) or ``both`` for plated
        through-holes.  The offset uses the same EasyEDA
        ``c_origin - canvas_origin`` transform as easyeda2kicad's
        ``generate_wrl_model`` and the rotation carries EasyEDA's
        ``c_rotation`` so pads and the OBJ model align in the 3D preview.
        """
        key = part.key
        if key in self._pad_cache:
            return self._pad_cache[key]
        result: tuple[
            list[PadGeometry],
            tuple[float, float, float],
            tuple[float, float, float],
        ] = ([], (0.0, 0.0, 0.0), (0.0, 0.0, 0.0))
        try:
            cad = self.get_cad_data(part)
            data_str = cad["packageDetail"]["dataStr"]
            canvas = data_str.get("canvas", "").split("~")
            if len(canvas) > 17:
                ox, oy = float(canvas[16] or 0), float(canvas[17] or 0)
            else:
                head = data_str.get("head", {})
                ox, oy = float(head.get("x", 0) or 0), float(head.get("y", 0) or 0)
            fp = EasyedaFootprintImporter(easyeda_cp_cad_data=cad).get_footprint()
            scale = 0.254  # 1 EasyEDA canvas unit = 0.254 mm

            def pad_side(p) -> str:
                # EasyEDA layer ids: 1 = TopLayer, 2 = BottomLayer, 11 = MultiLayer
                if p.hole_radius > 0 or p.layer_id not in (1, 2):
                    return "both"
                return "bottom" if p.layer_id == 2 else "top"

            def slot_vector(p) -> tuple[float, float]:
                """Vector between the two semicircle centres of an oval drill."""
                if p.hole_length <= 0:
                    return (0.0, 0.0)
                for field in (p.slot_outline, p.points):
                    vals = str(field or "").split()
                    if len(vals) == 4:
                        try:
                            x1, y1, x2, y2 = (float(v) for v in vals)
                            return ((x2 - x1) * scale, (y2 - y1) * scale)
                        except ValueError:
                            continue
                return (0.0, 0.0)

            pads = [
                PadGeometry(
                    cx=p.center_x - ox * scale,
                    cy=p.center_y - oy * scale,
                    width=p.width,
                    height=p.height,
                    rotation=p.rotation,
                    shape=p.shape,
                    hole_radius=p.hole_radius,
                    hole_length=p.hole_length,
                    hole_slot=slot_vector(p),
                    side=pad_side(p),
                )
                for p in fp.pads
            ]
            model = Easyeda3dModelImporter(
                easyeda_cp_cad_data=cad,
                download_raw_3d_model=False,
                canvas_origin_x=ox,
                canvas_origin_y=oy,
            ).output
            offset = (
                (model.translation.x, model.translation.y, model.translation.z)
                if model else (0.0, 0.0, 0.0)
            )
            rotation = (
                (model.rotation.x, model.rotation.y, model.rotation.z)
                if model else (0.0, 0.0, 0.0)
            )
            result = (pads, offset, rotation)
        except Exception:
            pass
        self._pad_cache[key] = result
        return result
