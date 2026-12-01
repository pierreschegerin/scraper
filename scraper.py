#!/usr/bin/env python3
"""Surveille le catalogue iPhone 15 Pro de CertiDeal."""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from html import escape
from pathlib import Path
from tempfile import NamedTemporaryFile
from urllib.parse import urljoin, urlsplit

import requests
from bs4 import BeautifulSoup, Tag


ROOT = Path(__file__).resolve().parent
STATE_PATH = ROOT / "state.json"
SNAPSHOT_PATH = ROOT / "tmp" / "last_page.html"
CATALOGUE_URL = "https://certideal.com/iphone-15-pro-416"
PAGINATION_URL = "https://certideal.com/modules/blocklayered/blocklayered-ajax.php"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
TIMEOUT = 15
CONDITIONS = {name.casefold(): name for name in (
    "Correct", "Très bon état", "Parfait état", "Premium"
)}
DEFAULT_PRICE_RULES = '{"Parfait état": 560.0, "Très bon état": 510.0}'
STORAGES = {"128": "128 Go", "256": "256 Go", "512": "512 Go", "1": "1 To"}
TITLE = re.compile(r"(iPhone 15 Pro)\s+((?:128|256|512)\s+Go|1\s+To)\s+(.+)", re.I)
EURO_AMOUNT = re.compile(r"([0-9]{1,3}(?:[ .\u00a0\u202f][0-9]{3})+|[0-9]+)(?:[,.]([0-9]{2}))?\s*€")
PRICE_EXCLUSIONS = "s, del, strike, .strike-price, .old-price, .retail-price, .prix-neuf"


class MonitorError(Exception):
    """Erreur à afficher sans trace technique ni secret."""


def normalize_condition(condition: str) -> str:
    return " ".join(condition.split()).casefold()


@dataclass(frozen=True)
class Offer:
    model: str
    storage: str
    color: str
    condition: str
    url: str
    price: Decimal

    @property
    def description(self) -> str:
        return f"{self.model} {self.storage} {self.color} · {self.condition}"


@dataclass(frozen=True)
class Filters:
    price_rules: dict[str, Decimal]
    storage: str

    @classmethod
    def from_env(cls) -> "Filters":
        raw_rules = os.getenv("PRICE_RULES", "").strip() or DEFAULT_PRICE_RULES
        try:
            rules = json.loads(raw_rules, parse_int=Decimal, parse_float=Decimal)
        except (ValueError, InvalidOperation):
            raise MonitorError("PRICE_RULES contient du JSON invalide.") from None
        if not isinstance(rules, dict) or any(
            not isinstance(price, Decimal) or not price.is_finite() or price < 0
            for price in rules.values()
        ):
            raise MonitorError("PRICE_RULES doit associer chaque état à un prix numérique positif ou nul.")
        price_rules = {normalize_condition(condition): price for condition, price in rules.items()}

        storage = "".join(os.getenv("TARGET_STORAGE", "128").split()).casefold()
        storage_by_value = {**STORAGES, **{v.replace(" ", "").casefold(): v for v in STORAGES.values()}}
        if storage and storage not in storage_by_value:
            raise MonitorError("TARGET_STORAGE doit correspondre à 128 Go, 256 Go, 512 Go, 1 To ou être vide.")

        return cls(price_rules, storage_by_value.get(storage, ""))

    def matches(self, offer: Offer) -> bool:
        ceiling = self.price_rules.get(normalize_condition(offer.condition))
        return (
            ceiling is not None
            and offer.price <= ceiling
            and (not self.storage or offer.storage == self.storage)
        )


def current_price(card: Tag) -> Decimal | None:
    prices = card.select_one(".product-price-container")
    if prices is None:
        return None

    for crossed_out in prices.select(PRICE_EXCLUSIONS):
        crossed_out.decompose()

    amounts = set()
    for node in prices.select(".product-price"):
        match = EURO_AMOUNT.fullmatch(node.get_text(" ", strip=True))
        if match:
            euros, cents = match.groups()
            euros = "".join(euros.split()).replace(".", "")
            amounts.add(Decimal(f"{euros}.{cents or '00'}"))
    return amounts.pop() if len(amounts) == 1 else None


def parse_offers(page: BeautifulSoup) -> dict[str, Offer]:
    listing = page.select_one("#product_list")
    if listing is None:
        raise MonitorError("Liste des produits CertiDeal introuvable.")

    offers = {}
    for card in listing.select(".ajax_block_product"):
        title_tag = card.select_one(".product-title")
        condition_tag = card.select_one(".label-feature-state")
        link = card.select_one("a[href]")
        title = " ".join(title_tag.stripped_strings) if title_tag else ""
        title_parts = TITLE.fullmatch(title)
        condition_text = " ".join(condition_tag.stripped_strings) if condition_tag else ""
        condition = CONDITIONS.get(normalize_condition(condition_text).lstrip("⭐★ "))
        url = urlsplit(urljoin(CATALOGUE_URL, link["href"])) if link else None
        price = current_price(card)

        if not (title_parts and condition and url and price is not None):
            raise MonitorError(f"Carte CertiDeal illisible ({title or 'titre absent'}).")
        if url.scheme != "https" or url.netloc != "certideal.com" or not url.path.startswith("/iphone-15-pro/"):
            raise MonitorError(f"Lien de fiche CertiDeal invalide ({title}).")

        model, storage, color = title_parts.groups()
        color = re.sub(r"\s+(?:SIM\s*\+\s*)?eSIM$", "", color, flags=re.I).strip()
        product_url = url._replace(fragment="").geturl()
        key = str(link.get("data-id") or url._replace(query="", fragment="").geturl())
        offer = Offer(model, STORAGES[storage.split()[0]], color, condition, product_url, price)
        # Le catalogue affiche une carte mobile et une carte ordinateur par produit.
        if key not in offers or price < offers[key].price:
            offers[key] = offer

    return offers


def fetch_paginated_offers(session: requests.Session) -> dict[str, Offer]:
    """Charge les pages via l’endpoint utilisé par les boutons du catalogue."""
    offers = {}
    page_number = 1
    while True:
        response = session.get(
            PAGINATION_URL,
            params={
                "id_category_layered": 416, "specific_mode": "generic",
                "orderby": "price", "orderway": "asc", "n": 60, "p": page_number,
            },
            headers={"X-Requested-With": "XMLHttpRequest", "Referer": CATALOGUE_URL},
            timeout=TIMEOUT,
        )
        response.raise_for_status()
        try:
            data = response.json()
        except ValueError:
            raise MonitorError("Réponse de pagination CertiDeal invalide.") from None
        if not isinstance(data, dict):
            raise MonitorError("Réponse de pagination CertiDeal invalide.")
        fragment = data.get("productList")
        total = data.get("nbRenderedProducts")
        if not isinstance(fragment, str) or type(total) is not int or total < 0:
            raise MonitorError("Réponse de pagination CertiDeal incomplète.")

        # Le JavaScript de CertiDeal redécode ce fragment après lecture du JSON.
        try:
            fragment = fragment.encode("latin-1").decode("utf-8")
        except UnicodeError:
            pass

        page_offers = parse_offers(BeautifulSoup(fragment, "html.parser"))
        if len(offers) + len(page_offers) > total or not offers.keys().isdisjoint(page_offers):
            raise MonitorError("La pagination CertiDeal a renvoyé un catalogue incohérent.")
        offers.update(page_offers)
        if len(offers) == total:
            return offers

        pagination = data.get("pagination", "")
        if not page_offers or not isinstance(pagination, str) or not BeautifulSoup(
            pagination, "html.parser"
        ).select_one("#pagination_next a[href]"):
            raise MonitorError("La pagination CertiDeal a renvoyé un catalogue incomplet.")
        page_number += 1


def load_offers(session: requests.Session, *, debug: bool, mock: bool) -> dict[str, Offer]:
    if mock:
        if not SNAPSHOT_PATH.is_file():
            raise MonitorError("Capture tmp/last_page.html introuvable. Lancez d’abord python scraper.py --debug.")
        return parse_offers(BeautifulSoup(SNAPSHOT_PATH.read_bytes(), "html.parser"))

    response = session.get(CATALOGUE_URL, timeout=TIMEOUT)
    if debug:
        SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
        SNAPSHOT_PATH.write_bytes(response.content)
    response.raise_for_status()
    page = BeautifulSoup(response.content, "html.parser")
    if page.select_one("#pagination_next a[href]"):
        return fetch_paginated_offers(session)

    offers = parse_offers(page)
    # Confirme un catalogue vide avant de retirer toutes les offres de l’historique.
    return offers or fetch_paginated_offers(session)


def load_state() -> dict[str, Decimal]:
    if not STATE_PATH.exists():
        return {}
    try:
        state = json.loads(STATE_PATH.read_text(encoding="utf-8"), parse_int=Decimal, parse_float=Decimal)
    except (ValueError, InvalidOperation):
        raise MonitorError("state.json contient du JSON invalide.") from None
    if not isinstance(state, dict) or any(
        not isinstance(price, Decimal) or not price.is_finite() or price < 0
        for price in state.values()
    ):
        raise MonitorError("state.json doit associer chaque identifiant à un prix numérique valide.")
    return state


def save_state(state: dict[str, Decimal]) -> None:
    SNAPSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    prices = {key: float(price) for key, price in state.items()}
    with NamedTemporaryFile("w", dir=SNAPSHOT_PATH.parent, encoding="utf-8", delete=False) as file:
        temporary_path = Path(file.name)
        try:
            json.dump(prices, file, indent=2, sort_keys=True, allow_nan=False)
            file.write("\n")
            file.close()
            temporary_path.replace(STATE_PATH)
        finally:
            temporary_path.unlink(missing_ok=True)


def format_price(price: Decimal) -> str:
    return f"{price:.2f}".replace(".", ",") + " €"


def send_alert(session: requests.Session, token: str, chat_id: str, offer: Offer) -> None:
    message = (
        f"{escape(offer.description)}\n"
        f"<b>{format_price(offer.price)}</b>\n"
        f'<a href="{escape(offer.url, quote=True)}">Voir sur CertiDeal</a>'
    )
    try:
        response = session.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            json={"chat_id": chat_id, "text": message, "parse_mode": "HTML"},
            timeout=TIMEOUT,
        )
    except requests.RequestException:
        raise MonitorError("La requête Telegram a échoué.") from None
    if not response.ok:
        raise MonitorError(f"Telegram a renvoyé le statut HTTP {response.status_code}.")
    try:
        result = response.json()
    except ValueError:
        raise MonitorError("Telegram a renvoyé une réponse invalide.") from None
    if not isinstance(result, dict) or result.get("ok") is not True:
        raise MonitorError("Telegram n’a pas confirmé l’envoi.")


def monitor(session: requests.Session, *, debug: bool, mock: bool) -> int:
    preview = debug or mock
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.getenv("TELEGRAM_CHAT_ID", "").strip()
    if not preview and not (token and chat_id):
        raise MonitorError("Renseignez TELEGRAM_BOT_TOKEN et TELEGRAM_CHAT_ID.")

    filters = Filters.from_env()
    state = load_state()
    offers = load_offers(session, debug=debug, mock=mock)
    updated = {key: price for key, price in state.items() if key in offers}
    sent = failed = matching = 0

    for key, offer in offers.items():
        matches = filters.matches(offer)
        matching += matches
        should_notify = matches and (key not in state or offer.price < state[key])
        if preview:
            label = "alerte simulée" if should_notify else "historique" if matches else "hors critères"
            print(f"[{label}] {offer.description} · {format_price(offer.price)} · {offer.url}")
        elif should_notify:
            try:
                send_alert(session, token, chat_id, offer)
            except MonitorError as error:
                failed += 1
                print(f"Envoi {key} en échec. {error}", file=sys.stderr)
            else:
                updated[key] = offer.price
                sent += 1

    if not preview and updated != state:
        save_state(updated)

    print(f"{len(offers)} offre(s) détectée(s), {matching} dans les critères, {sent} alerte(s) envoyée(s).")
    return int(failed > 0)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--debug", action="store_true", help="Sauvegarde le HTML et simule les alertes.")
    parser.add_argument("--mock", action="store_true", help="Relit le HTML local et simule les alertes.")
    args = parser.parse_args()
    try:
        with requests.Session() as session:
            session.headers["User-Agent"] = USER_AGENT
            return monitor(session, debug=args.debug, mock=args.mock)
    except requests.RequestException as error:
        print(f"Erreur de téléchargement CertiDeal. {error}", file=sys.stderr)
    except (MonitorError, OSError, ValueError) as error:
        print(f"Erreur. {error}", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
