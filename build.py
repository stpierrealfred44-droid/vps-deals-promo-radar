"""::ILANG [TYPE:module][PROJECT:vps-deals]
职责：按 site.ilang 和已核验数据生成静态站、sitemap、robots。
边界：过期下架，不发布猜测的价格、库存、日期或域名。
"""
import argparse
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from html import escape
import json
import os
from pathlib import Path
import re
import shutil
from string import Template
from urllib.parse import urlsplit
import xml.etree.ElementTree as ET

from config import ROOT, https_url, load


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def read_template(name, **values):
    return Template((ROOT / "templates" / (name + ".html")).read_text(encoding="utf-8")).substitute(values)


def end_time(value):
    if len(value) == 10:
        return datetime.fromisoformat(value).replace(tzinfo=UTC) + timedelta(days=1)
    timestamp = datetime.fromisoformat(value)
    if timestamp.tzinfo is None:
        raise ValueError("Expected an expiration time with a time zone")
    return timestamp


def fresh(offers, config, now):
    cutoff = now - timedelta(hours=int(config.render["max_age_hours"]))
    return [row for row in offers
            if datetime.fromisoformat(row["fetched_at"]) >= cutoff
            and (not row.get("valid_until") or end_time(row["valid_until"]) > now)]


def visible_date(value, long=False):
    if not value:
        return "No verified snapshot"
    date = datetime.fromisoformat(value).astimezone(UTC)
    return date.strftime("%b %d, %Y · %H:%M UTC" if long else "%b %d, %Y")


def route(row):
    return f'/deals/{row["provider_slug"]}-{slug(row["plan"])}/'


def amount(row):
    text = f'USD {Decimal(row["price"]):.2f}/mo' if "price" in row else "Price unavailable"
    return f"From {text}" if row["kind"] == "starting" and "price" in row else text


def render_offers(rows):
    if not rows:
        return '<p class="fine">No current price could be verified. Visit the provider for current terms.</p>'
    items = []
    for row in rows:
        specs = " · ".join(escape(row[key]) for key in ("cpu", "memory", "storage") if row.get(key))
        items.append(f'<li class="plan"><div><a href="{route(row)}">{escape(row["title"])}</a></div>'
                     f'<div><strong>{escape(amount(row))}</strong><p class="label">{escape(row["basis"])}</p></div>'
                     f'<p class="spec">{specs}</p></li>')
    return '<ul class="plans">' + "".join(items) + "</ul>"


def offer_schema(row, currency):
    result = {"@type": "Offer", "name": row["title"], "url": row["offer_url"],
              "seller": {"@type": "Organization", "name": row["provider"]}}
    if row.get("price"):
        if row["kind"] == "starting":
            result["priceSpecification"] = {"@type": "UnitPriceSpecification", "minPrice": row["price"],
                                           "priceCurrency": currency, "billingDuration": "P1M"}
        else:
            result["price"] = row["price"]
            result["priceCurrency"] = currency
    if row.get("valid_until"):
        result["priceValidUntil"] = row["valid_until"][:10]
    if row.get("availability"):
        result["availability"] = row["availability"]
    return result


def item_list(rows, base):
    return {"@type": "ItemList", "itemListElement": [
        {"@type": "ListItem", "position": index, "name": row["title"], "url": base + route(row)}
        for index, row in enumerate(rows, 1)]}


class Builder:
    def __init__(self, config, output, base_url, fetched_at, now):
        self.config = config
        self.output = output
        self.base = base_url
        self.fetched_at = fetched_at
        self.now = now
        self.pages = {}
        self.compare_link = '<a href="/compare/">Compare plans</a>' if config.render["compare"] == "true" else ""

    def page(self, path, title, description, body, schemas=(), crumbs=(), changed=None):
        if path in self.pages:
            raise ValueError(f"Duplicate page path: {path}")
        self.pages[path] = changed
        title = title + " | " + self.config.site["brand"]
        tags = []
        if self.base:
            canonical = escape(self.base + path)
            image = escape(self.base + "/assets/social.png")
            tags.append(f'<link rel="canonical" href="{canonical}">')
            tags.extend(f'<meta property="og:{key}" content="{value}">' for key, value in {
                "title": escape(title), "description": escape(description), "url": canonical,
                "type": "website", "image": image, "locale": self.config.site["locale"].replace("-", "_"),
            }.items())
            tags.append('<meta name="twitter:card" content="summary_large_image">')
            if crumbs:
                schemas = (*schemas, {"@type": "BreadcrumbList", "itemListElement": [
                    {"@type": "ListItem", "position": index, "name": name, "item": self.base + url}
                    for index, (name, url) in enumerate(crumbs, 1)]})
            if schemas:
                data = json.dumps({"@context": "https://schema.org", "@graph": schemas},
                                  ensure_ascii=False).replace("<", r"\u003c")
                tags.append('<script type="application/ld+json">' + data + '</script>')
        else:
            tags.append('<meta name="robots" content="noindex">')
        doc = read_template("layout", title=escape(title), description=escape(description),
                            locale=escape(self.config.site["locale"]), brand=escape(self.config.site["brand"]),
                            body=body, metadata="\n".join(tags), compare_link=self.compare_link)
        file = self.output / path.strip("/") / "index.html"
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(doc, encoding="utf-8")

    def build(self, offers, statuses):
        groups = defaultdict(list)
        for row in offers:
            groups[row["provider_slug"]].append(row)

        provider_blocks = []
        month = self.now.strftime("%B %Y")
        currency = self.config.site["currency"]
        brand = self.config.site["brand"]
        for provider in self.config.providers:
            rows = groups[provider.slug]
            if not rows:
                continue
            path = f"/providers/{provider.slug}/"
            status = statuses.get(provider.slug, {})
            note = f"{len(rows)} plans with an official price." if rows else "No current price could be verified."
            provider_blocks.append(f'<article class="provider"><h3><a href="{path}">{escape(provider.name)}</a></h3><p>{note}</p></article>')
            name = f"{provider.name} VPS pricing"
            intro = note + " Check the provider’s billing terms and local availability before ordering."
            service = {"@type": "Service", "name": name,
                       "provider": {"@type": "Organization", "name": provider.name, "url": provider.home},
                       "offers": [offer_schema(row, currency) for row in rows]}
            comparable = [row for row in rows if row.get("price") and row["kind"] == "standard"]
            if len(comparable) > 1 and len({row["basis"] for row in comparable}) == 1:
                prices = sorted(Decimal(row["price"]) for row in comparable)
                service["offers"] = {"@type": "AggregateOffer", "lowPrice": str(prices[0]),
                                     "highPrice": str(prices[-1]), "priceCurrency": currency,
                                     "offerCount": len(comparable), "offers": service["offers"]}
            body = read_template("provider", provider=escape(provider.name), source=escape(provider.source),
                                 intro=escape(intro), offers=render_offers(rows))
            self.page(path, f"{name} in {month}", intro, body, [service],
                      [(brand, "/"), (provider.name, path)],
                      max((row["changed_at"] for row in rows), default=status.get("fetched_at") if rows else None))
            for row in rows:
                deal_path = route(row)
                intro = f'{row["title"]} is listed at {amount(row)}. Check the official source for region, terms and checkout price.'
                specs = "".join(f'<div><dt>{label}</dt><dd>{escape(row[key])}</dd></div>'
                                for key, label in (("memory", "Memory"), ("cpu", "CPU"),
                                                   ("storage", "Storage"), ("transfer", "Transfer"))
                                if row.get(key))
                affiliate = ""
                if provider.affiliate:
                    affiliate = (f'<a class="button" href="{escape(provider.affiliate)}" rel="sponsored">Visit provider through affiliate link</a>'
                                 '<p class="fine">We may earn a commission from this affiliate link.</p>')
                body = read_template("deal", provider=escape(provider.name), provider_path=path,
                                     plan=escape(row["title"]), price_kind="STARTING PRICE" if row["kind"] == "starting" else "PUBLISHED MONTHLY RATE",
                                     intro=escape(intro), price_display=escape(amount(row)), basis=escape(row["basis"]),
                                     source=escape(row["source_url"]), affiliate=affiliate, specifications=specs,
                                     timestamp=escape(row["fetched_at"]), checked=visible_date(row["fetched_at"], long=True))
                self.page(deal_path, f'{row["title"]} · {amount(row)} · {month}', intro, body,
                          [offer_schema(row, currency)], [(brand, "/"), (provider.name, path), (row["plan"], deal_path)],
                          row["changed_at"])
        latest_change = max((row["changed_at"] for row in offers), default=None)
        listing = render_offers(offers)
        body = read_template("index", count=len(offers), sources=len(groups.keys() & {row["provider_slug"] for row in offers}),
                             checked=visible_date(self.fetched_at), compare_link=self.compare_link, offers=listing,
                             providers="".join(provider_blocks))
        self.page("/", f"Compare verified U.S. VPS prices · {month}",
                  "Compare official U.S. VPS prices, hardware and billing conditions. See each provider’s source and last verification date.",
                  body, [item_list(offers, self.base)], changed=latest_change)
        if self.compare_link:
            body = read_template("compare", offers=listing)
            self.page("/compare/", f"Compare VPS plans by price and specs · {month}",
                      "Compare listed monthly VPS prices, CPU, RAM, storage and billing terms in one view.",
                      body, [item_list(offers, self.base)], [(brand, "/"), ("Compare", "/compare/")],
                      changed=latest_change)
        self.page("/methodology/", "How we verify prices and label affiliate links",
                  "Learn how VPS Deals verifies prices, labels entry rates and removes unconfirmed listings.",
                  read_template("methodology"), crumbs=[(brand, "/"), ("Methodology", "/methodology/")])
        robots = "User-agent: *\nDisallow: /\n"
        if self.base:
            root = ET.Element("urlset", xmlns="http://www.sitemaps.org/schemas/sitemap/0.9")
            for path, changed in sorted(self.pages.items()):
                entry = ET.SubElement(root, "url")
                ET.SubElement(entry, "loc").text = self.base + path
                if changed:
                    ET.SubElement(entry, "lastmod").text = changed
            ET.indent(root, space="  ")
            ET.ElementTree(root).write(self.output / "sitemap.xml", encoding="utf-8", xml_declaration=True)
            robots = f"User-agent: *\nAllow: /\n\nSitemap: {self.base}/sitemap.xml\n"
        (self.output / "robots.txt").write_text(robots, encoding="utf-8")
        shutil.copytree(ROOT / "assets", self.output / "assets", dirs_exist_ok=True)
        (self.output / "404.html").write_text(read_template("layout",
            title="Page not found", description="This listing is unavailable.",
            locale=escape(self.config.site["locale"]), brand=escape(brand),
            body='<h1>Page not found.</h1><p><a href="/">See current VPS prices</a></p>',
            metadata='<meta name="robots" content="noindex">', compare_link=self.compare_link), encoding="utf-8")
        (self.output / "_redirects").write_text(
            "/providers/namecheap /404.html 404\\n"
            "/providers/namecheap/ /404.html 404\\n"
            "/providers/namecheap/index.html /404.html 404\\n"
            "/providers/bluehost /404.html 404\\n"
            "/providers/bluehost/ /404.html 404\\n"
            "/providers/bluehost/index.html /404.html 404\\n",
            encoding="utf-8",
        )
        print(f"Built {len(self.pages)} pages with {len(offers)} verified listings")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--data", type=Path, default=ROOT / "data" / "offers.json")
    parser.add_argument("--output", type=Path, default=ROOT / "site")
    args = parser.parse_args()
    config = load()
    base_url = config.site["base_url"] or os.environ.get(config.render["base_url_env"], "")
    if base_url:
        base_url = https_url(base_url.rstrip("/"))
        origin = urlsplit(base_url)
        if origin.path or origin.query or origin.fragment:
            parser.error("The site URL must be an HTTPS origin")
    output = args.output.resolve()
    if not output.is_relative_to(ROOT) or output == ROOT or output.name != "site":
        parser.error("The output must be a dedicated site directory inside this repository")
    if output.exists() and not (output / ".vps-deals-generated").is_file():
        parser.error("Refusing to replace a directory that is not build output")
    data = json.loads(args.data.read_text(encoding="utf-8")) if args.data.exists() else {}
    now = datetime.now(UTC)
    providers = {p.slug for p in config.providers}
    offers = fresh([r for r in data.get("offers", []) if r["provider_slug"] in providers], config, now)
    offers.sort(key=lambda r: (Decimal(r.get("price", "Infinity")), r["title"]))
    staging = output.with_name(f".site-build-{os.getpid()}")
    staging.mkdir(parents=True)
    try:
        Builder(config, staging, base_url, data.get("fetched_at"), now).build(offers, data.get("statuses", {}))
        (staging / ".vps-deals-generated").touch()
        if output.exists():
            shutil.rmtree(output)
        staging.replace(output)
    finally:
        if staging.exists():
            shutil.rmtree(staging)


if __name__ == "__main__":
    main()
