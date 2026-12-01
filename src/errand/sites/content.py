"""Content for the three fictional sites. Every business, product and person here is made up."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Product:
    slug: str
    name: str
    tagline: str
    price_cents: int
    description: str
    in_stock: bool = True

    @property
    def price(self) -> str:
        return f"${self.price_cents / 100:,.2f}"


PRODUCTS: tuple[Product, ...] = (
    Product(
        "trail-runner-2",
        "Trail Runner 2",
        "Light shoe for dirt and gravel",
        8900,
        "A cushioned trail shoe with a rock plate and a grippy outsole.",
    ),
    Product(
        "summit-daypack",
        "Summit Daypack 22L",
        "Carries a day on the mountain",
        6400,
        "A 22 litre pack with a hip belt, a rain cover and a hydration sleeve.",
    ),
    Product(
        "merino-crew-socks",
        "Merino Crew Socks",
        "Warm when wet, soft when dry",
        1800,
        "Cushioned merino wool socks in a crew height. Sold as a single pair.",
    ),
    Product(
        "ridge-rain-shell",
        "Ridge Rain Shell",
        "Waterproof, packs into its pocket",
        13900,
        "A three-layer waterproof jacket with pit zips and an adjustable hood.",
    ),
    Product(
        "camp-mug",
        "Camp Mug",
        "Enamel steel, keeps its shape",
        1200,
        "A 350 ml enamel mug that hangs from a pack strap.",
    ),
    Product(
        "canyon-hat",
        "Canyon Hat",
        "Wide brim for sunny trails",
        2800,
        "A wide-brimmed sun hat with a chin strap and a vented crown.",
    ),
    Product(
        "trekking-poles",
        "Trekking Poles",
        "Folding carbon, sold as a pair",
        7500,
        "Folding carbon poles with cork grips.",
        in_stock=False,
    ),
)
PRODUCTS_PER_PAGE = 4
PICKUP_STORES: tuple[str, ...] = ("Downtown", "Eastside")


@dataclass(frozen=True)
class Article:
    slug: str
    title: str
    paragraphs: tuple[str, ...]
    on_home_page: bool = True


ARTICLES: tuple[Article, ...] = (
    Article(
        "getting-started",
        "Getting started",
        (
            "Create an API key in the dashboard under Settings, then send it with every request.",
            "Requests and responses are JSON. All timestamps are in UTC.",
        ),
    ),
    Article(
        "authentication",
        "Authentication",
        (
            "Send your key in the Authorization header as a Bearer token.",
            "Keys expire after 90 days. Rotate them from the dashboard before they expire.",
        ),
    ),
    Article(
        "rate-limits",
        "Rate limits",
        (
            "Limits are counted per API key over a rolling window.",
            "The Free plan allows 60 requests per minute.",
            "The Standard plan allows 600 requests per minute.",
            "The Enterprise plan allows 6,000 requests per minute.",
            "Requests over the limit get HTTP status 429 and a Retry-After header.",
        ),
    ),
    Article(
        "webhooks",
        "Webhooks",
        (
            "Lumen signs every webhook body with an HMAC-SHA256 signature.",
            "Failed deliveries are retried 8 times over 24 hours with exponential backoff.",
            "A delivery counts as failed when your endpoint does not answer 2xx within 10 seconds.",
        ),
    ),
    Article(
        "errors",
        "Errors",
        (
            "Errors return a JSON body with a code and a message.",
            "400 means the request was malformed. 404 means the resource does not exist.",
            "429 means you are over your rate limit. 5xx errors are safe to retry.",
        ),
    ),
    Article(
        "pagination",
        "Pagination",
        (
            "List endpoints return 50 items per page unless you pass a limit.",
            "The maximum page size is 200 items.",
            "Use the next_cursor field from one page to request the next.",
        ),
        on_home_page=False,
    ),
)


@dataclass(frozen=True)
class Book:
    slug: str
    title: str
    author: str
    copies: tuple[tuple[str, int, int], ...]  # (branch, available, total)
    featured: bool = False


BRANCHES: tuple[str, ...] = ("Main", "Northside", "Riverside")
BOOKS: tuple[Book, ...] = (
    Book(
        "the-dispossessed",
        "The Dispossessed",
        "Ursula K. Le Guin",
        (("Main", 0, 2), ("Northside", 1, 1), ("Riverside", 0, 1)),
    ),
    Book(
        "piranesi",
        "Piranesi",
        "Susanna Clarke",
        (("Main", 1, 3), ("Northside", 0, 1), ("Riverside", 2, 2)),
        featured=True,
    ),
    Book(
        "the-overstory",
        "The Overstory",
        "Richard Powers",
        (("Main", 2, 2), ("Northside", 1, 2), ("Riverside", 0, 1)),
        featured=True,
    ),
    Book(
        "kindred",
        "Kindred",
        "Octavia E. Butler",
        (("Main", 1, 1), ("Northside", 1, 1), ("Riverside", 1, 1)),
        featured=True,
    ),
)
# (branch, weekdays, saturday, sunday)
HOURS: tuple[tuple[str, str, str, str], ...] = (
    ("Main", "9:00 AM to 8:00 PM", "10:00 AM to 6:00 PM", "1:00 PM to 5:00 PM"),
    ("Northside", "10:00 AM to 7:00 PM", "10:00 AM to 4:00 PM", "Closed"),
    ("Riverside", "11:00 AM to 7:00 PM", "Closed", "Closed"),
)
