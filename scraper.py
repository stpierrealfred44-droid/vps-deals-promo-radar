"""::ILANG [TYPE:module][PROJECT:vps-deals]
职责：按 site.ilang 抓官方可验证价格并记录时间。
边界：拒绝登录、反爬绕过、臆测价格和临时促销期限。
"""
import argparse
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import json
from pathlib import Path
import re
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from urllib.robotparser import RobotFileParser

from config import ROOT, https_url, load

VOID = set("area base br col embed hr img input link meta param source track wbr".split())
SIZE = re.compile(r"(\d+(?:\.\d+)?) (MiB|GiB|MB|GB|TB)(?: SSD(?: NVMe)?)?$")
LIMIT = 6_000_000


@dataclass
class Node:
    tag: str
    attrs: dict = field(default_factory=dict)
    parent: "Node | None" = None
    content: list = field(default_factory=list)

    def text(self):
        body = " ".join(x.text() if isinstance(x, Node) else x for x in self.content)
        return " ".join(body.split())

    def walk(self, tag=None):
        for node in self.content:
            if isinstance(node, Node):
                if not tag or node.tag == tag:
                    yield node
                yield from node.walk(tag)

    def has_class(self, name):
        return name in self.attrs.get("class", "").split()


class Document(HTMLParser):
    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.root = Node("root")
        self.current = self.root
        self.feed(html)
        self.close()

    def handle_starttag(self, tag, attrs):
        node = Node(tag, {k: v or "" for k, v in attrs}, self.current)
        self.current.content.append(node)
        if tag not in VOID:
            self.current = node

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        node = self.current
        while node.parent:
            if node.tag == tag:
                self.current = node.parent
                return
            node = node.parent

    def handle_data(self, data):
        if self.current.tag not in {"style", "script"}:
            self.current.content.append(data)


class SameSiteRedirects(HTTPRedirectHandler):
    def redirect_request(self, request, fp, code, msg, headers, newurl):
        old, new = urlsplit(request.full_url), urlsplit(https_url(newurl))
        if old.netloc != new.netloc:
            raise ValueError(f"Source redirected to a different official host: {new.netloc}")
        return super().redirect_request(request, fp, code, msg, headers, newurl)


def download(url, user_agent, accept):
    headers = {"User-Agent": user_agent, "Accept": accept, "Accept-Encoding": "identity"}
    with build_opener(SameSiteRedirects()).open(Request(https_url(url), headers=headers), timeout=18) as response:
        body = response.read(LIMIT + 1)
        if len(body) > LIMIT:
            raise ValueError("Source too large")
        return body.decode(response.headers.get_content_charset() or "utf-8", errors="replace")


def respect_robots(source, user_agent):
    url = urlsplit(source)
    robots = f"{url.scheme}://{url.netloc}/robots.txt"
    try:
        content = download(robots, user_agent, "text/plain")
    except HTTPError as error:
        if error.code in {404, 410}:
            return
        raise
    if re.search(r"(?i)<(?:html|body|title)\b", content):
        raise ValueError("robots.txt response was an HTML page")
    parser = RobotFileParser(robots)
    parser.parse(content.splitlines())
    if not parser.can_fetch(user_agent, source):
        raise ValueError("Source disallowed by robots.txt")


def price(value):
    parsed = Decimal(str(value).strip().removeprefix("$").strip().replace(",", ""))
    if not parsed.is_finite() or not Decimal("0") < parsed < Decimal("100000"):
        raise ValueError("Price outside supported positive range")
    return str(parsed.quantize(Decimal("0.01")))


def digitalocean(content, provider):
    in_basic = False
    for node in Document(content).root.walk():
        if node.tag == "h3":
            in_basic = node.text() in provider.plans
        if node.tag != "table" or not in_basic:
            continue
        if not {"Memory", "vCPU", "Transfer", "SSD", "$/mo"} <= {header.text() for header in node.walk("th")}:
            raise ValueError("Basic Droplets table does not explicitly label USD monthly pricing")
        for row in node.walk("tr"):
            cells = [cell.text() for cell in row.walk("td")]
            if len(cells) != 6:
                continue
            memory, cpu, transfer, disk, hourly, monthly = cells
            if (not all(SIZE.fullmatch(x.replace(",", "")) for x in (memory, transfer, disk))
                    or not re.fullmatch(r"\d+ vCPUs?", cpu)
                    or not monthly.startswith("$")):
                continue
            yield {"plan": f"Basic Droplet ({memory}, {cpu})", "price": price(monthly),
                   "memory": memory, "cpu": cpu, "storage": disk, "transfer": transfer,
                   "basis": "Monthly cap · hourly billing", "kind": "standard"}
        return


def linode(content, provider):
    plans = json.loads(content, parse_float=Decimal)["data"]
    for plan in plans:
        if plan["id"] not in provider.plans:
            continue
        if plan.get("deprecated") or plan.get("retired"):
            continue
        if not re.fullmatch(r"(?:Nanode|Linode) \d+GB", plan["label"]):
            continue
        yield {"plan": plan["label"], "price": price(plan["price"]["monthly"]),
               "memory": f"{plan['memory']:,} MiB", "cpu": f"{plan['vcpus']} vCPU" + ("s" if plan["vcpus"] != 1 else ""),
               "storage": f"{plan['disk'] // 1024} GiB", "transfer": f"{plan['transfer']:,} GB",
               "basis": "Published base monthly rate · regional rates may differ", "kind": "standard"}


def ovhcloud(content, provider):
    tree = Document(content).root
    for cost in (n for n in tree.walk("span") if n.has_class("price-value")):
        box = cost
        while box.parent and not box.has_class("ods_product_card"):
            box = box.parent
        if not box.has_class("ods_product_card"):
            continue
        models = set(re.findall(r"\bVPS-\d+\b", box.text()))
        if len(models) != 1:
            continue
        model = models.pop()
        prefixes = [n.text() for n in box.walk("span") if n.has_class("price-prefix")]
        suffixes = [n.text() for n in box.walk("span") if n.has_class("price-suffix")]
        prices = [n for n in box.walk("span") if n.has_class("price-value")]
        if model not in provider.plans or prefixes != ["Starting at"] or suffixes != ["/month"] or len(prices) != 1 or not cost.text().startswith("$"):
            continue
        specs = [n.text() for n in box.walk("p") if n.has_class("ods-spec")]
        cpu = next((s for s in specs if re.fullmatch(r"\d+ vCores?", s)), "")
        memory = next((s.removesuffix(" RAM") for s in specs if re.fullmatch(r"\d+ GB RAM", s)), "")
        storage = next((s for s in specs if re.fullmatch(r"\d+ GB SSD NVMe", s)), "")
        if cpu and memory and storage:
            yield {"plan": model, "price": price(cost.text()), "cpu": cpu,
                   "memory": memory, "storage": storage, "transfer": "",
                   "basis": "Starting monthly price · taxes excluded · check term at checkout", "kind": "starting"}


def hostinger(content, provider):
    tree = Document(content).root
    for card in tree.walk("div"):
        if not card.has_class("h-pricing-card"):
            continue
        titles = [node.text() for node in card.walk() if node.has_class("h-pricing-card__title")]
        if not titles or titles[0] not in provider.plans:
            continue
        current = [node for node in card.walk("span")
                   if node.has_class("h-pricing-card__current-price")]
        values = [node.text() for node in current[0].walk("span")
                  if node.has_class("hw-price__value")] if current else []
        renewal = next((node.text() for node in card.walk()
                        if node.has_class("h-pricing-card__renewal-price")), "")
        paid = re.search(r"Today you pay \$([\d,.]+) for (\d+) months", renewal)
        renews = re.search(r"Renews at \$([\d,.]+)/mo for (\d+) months", renewal)
        if len(values) != 1 or not paid or not renews:
            continue
        body = card.text()
        cpu = re.search(r"\b(\d+) vCPU cores?\b", body, re.I)
        memory = re.search(r"\b(\d+ GB) RAM\b", body, re.I)
        storage = re.search(r"\b(\d+ GB) NVMe disk space\b", body, re.I)
        transfer = re.search(r"\b(\d+ TB) bandwidth\b", body, re.I)
        basis = (f"Introductory {paid.group(2)}-month prepaid term (USD {paid.group(1)} total); "
                 f"renews at USD {renews.group(1)}/mo for {renews.group(2)} months")
        yield {"plan": titles[0], "price": price(values[0]),
               "cpu": f"{cpu.group(1)} vCPU" if cpu else "",
               "memory": memory.group(1) if memory else "",
               "storage": storage.group(1) + " NVMe" if storage else "",
               "transfer": transfer.group(1) if transfer else "",
               "basis": basis, "kind": "starting"}


def contabo(content, provider):
    tree = Document(content).root
    for table in tree.walk("table"):
        headers = {cell.text().casefold() for cell in table.walk("th")}
        if not {"plan", "monthly contract"} <= headers:
            continue
        for row in table.walk("tr"):
            cells = [cell.text() for cell in row.walk("td")]
            if len(cells) < 2 or cells[0] not in provider.plans:
                continue
            usd = re.findall(r"\$\s*([\d,]+(?:\.\d{2})?)", cells[1])
            if len(usd) != 1:
                continue
            yield {"plan": cells[0], "price": price(usd[0]), "cpu": "", "memory": "",
                   "storage": "", "transfer": "",
                   "basis": "Monthly contract price in USD · VAT excluded · confirm checkout price",
                   "kind": "standard"}


ADAPTERS = {"digitalocean": digitalocean, "linode": linode, "ovhcloud": ovhcloud,
            "hostinger": hostinger, "contabo": contabo}


def refresh(config, now, previous, fixture_dir=None):
    old_offers = {(x["provider_slug"], x["plan"], x["currency"]): x
                  for x in previous.get("offers", [])}
    all_offers = []
    statuses = {}
    for provider in config.providers:
        dedup = {}
        conflicts = set()
        try:
            if config.site["currency"] != "USD" or config.site["locale"] != "en-US":
                raise ValueError("This source adapter has not been verified for this locale")
            if fixture_dir:
                content = (fixture_dir / f"{provider.adapter}.html").read_text(encoding="utf-8")
            else:
                respect_robots(provider.source, config.site["user_agent"])
                content = download(provider.source, config.site["user_agent"], "text/html,application/json")
            for plan in ADAPTERS[provider.adapter](content, provider):
                row = {
                    **plan, "provider": provider.name, "provider_slug": provider.slug,
                    "title": f"{provider.name} {plan['plan']}", "currency": config.site["currency"],
                    "offer_url": provider.source if provider.adapter != "linode" else provider.home,
                    "source_url": provider.source, "fetched_at": now,
                }
                row = {key: value for key, value in row.items()
                       if key not in {"title", "price", "currency", "offer_url", "valid_until", "source_url", "fetched_at"} or key in config.fields}
                key = (provider.slug, plan["plan"], config.site["currency"])
                if key in dedup and dedup[key] != row:
                    conflicts.add(key)
                dedup[key] = row
            for key in conflicts:
                del dedup[key]
            if not dedup:
                raise ValueError("No unambiguous current plans found")
        except (OSError, ValueError, KeyError, InvalidOperation) as error:
            statuses[provider.slug] = {"state": "unverified", "fetched_at": now, "reason": str(error)[:180]}
            continue
        for key, row in dedup.items():
            old = old_offers.get(key)
            same = old and {k: v for k, v in old.items() if k not in {"fetched_at", "changed_at"}} == {k: v for k, v in row.items() if k != "fetched_at"}
            row["changed_at"] = old.get("changed_at", now) if same else now
            all_offers.append(row)
        statuses[provider.slug] = {"state": "verified", "fetched_at": now, "count": len(dedup)}
    return {"schema": 1, "fetched_at": now, "statuses": statuses, "offers": all_offers}


def main():
    cli = argparse.ArgumentParser()
    cli.add_argument("--output", type=Path, default=ROOT / "data" / "offers.json")
    cli.add_argument("--fixtures", type=Path, help="Read saved provider pages for local parser tests")
    args = cli.parse_args()
    if args.fixtures and args.output.resolve() == (ROOT / "data" / "offers.json").resolve():
        cli.error("Fixture results require a separate --output path")
    previous = json.loads(args.output.read_text(encoding="utf-8")) if args.output.exists() else {}
    data = refresh(load(), datetime.now(UTC).isoformat(timespec="seconds"), previous, args.fixtures)
    for slug, status in data["statuses"].items():
        print(f"{slug}: {status['state']} ({status.get('count', status.get('reason'))})")
    if not data["offers"]:
        cli.exit(1, "Official prices could not be verified. Existing snapshot preserved.\n")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix(".json.tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temporary.replace(args.output)


if __name__ == "__main__":
    main()

