from __future__ import annotations

import httpx
import pytest


@pytest.fixture
def client(sites: str) -> httpx.Client:
    return httpx.Client(base_url=sites, follow_redirects=True)


def test_every_site_serves_its_home_page(client: httpx.Client) -> None:
    for path, title in [
        ("/", "errand practice sites"),
        ("/shop", "Trailhead Outfitters"),
        ("/docs", "Lumen API docs"),
        ("/library", "Riverbend Public Library"),
    ]:
        response = client.get(path)
        assert response.status_code == 200
        assert f"<title>{title}</title>" in response.text


def test_shop_paging_search_and_stock(client: httpx.Client) -> None:
    assert "Canyon Hat" not in client.get("/shop").text
    assert "Canyon Hat" in client.get("/shop?page=2").text
    assert "Page 2 of 2" in client.get("/shop?page=99").text
    assert "Trekking Poles</a>, $75.00, out of stock" in client.get("/shop/search?q=poles").text
    assert "Out of stock" in client.get("/shop/p/trekking-poles").text
    assert client.get("/shop/p/nothing").status_code == 404


def test_shop_cart_validation_reservation_and_payment(client: httpx.Client) -> None:
    assert client.get("/shop/checkout").url.path == "/shop/cart"  # empty cart
    assert client.post("/shop/cart/add", data={"slug": "camp-mug", "qty": "11"}).status_code == 400
    assert client.post("/shop/cart/add", data={"slug": "trekking-poles"}).status_code == 400
    cart = client.post("/shop/cart/add", data={"slug": "camp-mug", "qty": "3"})
    assert "Camp Mug, quantity 3, $36.00" in cart.text
    assert "Subtotal: $36.00" in cart.text
    assert client.post("/shop/reserve", data={}).status_code == 400
    assert client.post("/shop/pay", data={"card": "4242"}).status_code == 403
    done = client.post("/shop/reserve", data={"store": "Downtown"})
    assert "Your reservation is confirmed. Pick up at the Downtown store" in done.text
    assert "Your cart is empty." in client.get("/shop/cart").text


def test_docs_search_finds_unlinked_articles(client: httpx.Client) -> None:
    assert "/docs/pagination" not in client.get("/docs").text
    found = client.get("/docs/search", params={"q": "maximum page size"}).text
    assert "/docs/pagination" in found
    assert "Nothing in the docs" in client.get("/docs/search", params={"q": "zebra"}).text


def test_library_pages(client: httpx.Client) -> None:
    book = client.get("/library/book/the-overstory").text
    assert "<td>Main</td><td>2 of 2 copies available</td>" in book
    assert "Saturday" in client.get("/library/hours").text
    assert "Kindred" in client.get("/library/search", params={"q": "butler"}).text
    assert client.post("/library/account", data={"card": "1", "pin": "2"}).status_code == 403


def test_errors(client: httpx.Client) -> None:
    assert client.get("/nope").status_code == 404
    assert client.post("/shop").status_code == 404
    assert client.request("PUT", "/shop").status_code == 501
