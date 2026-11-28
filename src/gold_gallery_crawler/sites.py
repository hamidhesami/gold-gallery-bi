"""Per-gallery discovery and parsing configuration."""

from dataclasses import dataclass
import re
from urllib.parse import urlparse


@dataclass(frozen=True)
class Site:
    key: str
    name: str
    domain: str
    sitemap: str | None
    product_pattern: str
    workers: int = 3

    def is_product(self, url: str) -> bool:
        parsed = urlparse(url)
        return (parsed.hostname or "").removeprefix("www.") == self.domain and bool(
            re.search(self.product_pattern, parsed.path, re.I)
        )


SITES = {
    s.key: s
    for s in [
        Site("kia", "کیا", "kia-gallery.com", "https://kia-gallery.com/sitemap.xml", r"^/fa/product/\d+/[^/]+/?$", workers=1),
        Site("doris", "درریس", "doris.ir", "https://api.dorris.ir/sitemap.xml", r"^/product/\d+(?:/[^/]+)?/?$"),
        Site("parasteh", "پرسته", "parasteh.com", "https://parasteh.com/wp-sitemap.xml", r"^/product/[^/]+/?$"),
        Site("taj", "تاج", "tajgold.net", "https://tajgold.net/SiteMap.xml", r"^/product/[^/]+/?$"),
        Site("saatchi", "ساعتچی", "saatchico.com", "https://saatchico.com/sitemap.xml", r"/[a-z]{2}\d{2,5}/?$"),
        Site("mio", "میوگلد", "mio-gold.ir", "https://mio-gold.ir/sitemap.xml", r"^/product/[^/]+/?$"),
        Site("eli", "الی گالری", "eligoldgallery.com", "https://eligoldgallery.com/sitemap_index.xml", r"^/product/[^/]+/?$"),
        Site("avanegare", "آوانگاره", "avanegare.com", "https://avanegare.com/wp-sitemap.xml", r"^/shop/[^/]+/?$"),
        Site("ora", "اوراگالری", "oragallery.com", "https://oragallery.com/sitemap.xml", r"^/products/[^/]+/?$"),
    ]
}
