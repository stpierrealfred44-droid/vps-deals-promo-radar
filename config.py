"""::ILANG [TYPE:module][PROJECT:vps-deals]
职责：解析实际配置，验证允许的页面与字段。
边界：只读配置，禁止默认伪造域名和厂商。
"""
from dataclasses import dataclass
from pathlib import Path
import re
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent


def https_url(value: str) -> str:
    parsed = urlsplit(value)
    if (parsed.scheme != "https" or not parsed.hostname or parsed.username
            or parsed.password or parsed.port not in (None, 443)
            or any(char.isspace() for char in value)):
        raise ValueError(f"Expected a public HTTPS URL: {value!r}")
    return value


@dataclass(frozen=True)
class Provider:
    name: str
    home: str
    source: str
    affiliate: str
    slug: str
    adapter: str
    plans: tuple[str, ...]


@dataclass(frozen=True)
class Config:
    site: dict
    fields: frozenset
    render: dict
    providers: tuple[Provider, ...]


def load(path=ROOT / ".ilang" / "site.ilang") -> Config:
    lines = path.read_text(encoding="utf-8").splitlines()
    if lines[:1] != ["::ILANG"] or not lines[1].startswith("[TYPE:config]"):
        raise ValueError("Invalid I-Lang configuration header")
    site_line = next(line for line in lines if line.startswith("::STATE{@SITE,"))
    site = dict(re.findall(r"(\w+):\s*([^,}]*)", site_line))
    site = {key: value.strip() for key, value in site.items()}
    if not {"brand", "niche", "domain", "base_url", "locale", "currency", "user_agent"} <= site.keys():
        raise ValueError("Missing @SITE fields")
    if not re.fullmatch("[A-Z]{3}", site["currency"]):
        raise ValueError("Expected ISO currency")
    if site["base_url"]:
        u = urlsplit(https_url(site["base_url"]))
        if u.path not in ("", "/") or u.query or u.fragment or site["domain"] != u.netloc:
            raise ValueError("base_url and domain must identify the same HTTPS origin")
    module = None
    render = {}
    fields = set()
    providers = []
    for raw in lines[2:]:
        line = raw.strip()
        if match := re.match(r"::MODULE\{(\w+)", line):
            module = match.group(1)
        elif line.startswith("::"):
            module = None
        elif line and module == "PROVIDERS":
            name, home, source, affiliate, slug, adapter, plans = (p.strip() for p in line.split("|"))
            if not name or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", slug):
                raise ValueError(f"Invalid provider: {line!r}")
            providers.append(Provider(name, https_url(home), https_url(source), https_url(affiliate) if affiliate else "", slug, adapter, tuple(p.strip() for p in plans.split(",") if p.strip())))
        elif line and module == "FIELDS":
            fields.update(line.split())
        elif line and module == "RENDER":
            key, value = line.split(":", 1)
            render[key] = value.strip()
    if not providers or len({p.slug for p in providers}) != len(providers):
        raise ValueError("Expected unique provider identifiers")
    if not {"title", "offer_url", "source_url", "fetched_at"} <= fields:
        raise ValueError("Missing mandatory offer fields")
    if not {"compare", "max_age_hours", "interval_hours", "cron", "base_url_env"} <= render.keys():
        raise ValueError("Missing rendering settings")
    if int(render["interval_hours"]) != 6 or int(render["max_age_hours"]) < 12:
        raise ValueError("Invalid schedule or freshness cutoff")
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", render["base_url_env"]):
        raise ValueError("Invalid base URL environment variable name")
    return Config(site, frozenset(fields), render, tuple(providers))
