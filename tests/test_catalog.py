"""Tests: catalogue merge, priceability rules, search shape (§5.2/§5.4)."""
import tempfile
import unittest
from pathlib import Path

from app import catalog


class FakeClient:
    """Stands in for CoinGeckoClient with fixture payloads."""

    def coins_markets(self, page=1, per_page=250, **kw):
        if page > 1:
            return []
        return [
            {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin",
             "image": "img/btc.png", "current_price": 50000.0,
             "price_change_percentage_24h": 1.5, "market_cap": 10**12},
            {"id": "solana", "symbol": "sol", "name": "Solana",
             "image": "img/sol.png", "current_price": 60.0,
             "price_change_percentage_24h": -2.0, "market_cap": 10**10},
        ]

    def rwas_list(self):
        return [
            {"id": "tesla", "symbol": "tsla", "name": "Tesla", "asset_type": "stock"},
            {"id": "obscure-etf", "symbol": "obf", "name": "Obscure ETF",
             "asset_type": "etf"},
        ]

    def rwas_markets(self, page=1, per_page=250):
        if page > 1:
            return []
        return [
            {"id": "tesla", "symbol": "tsla", "name": "Tesla",
             "asset_type": "stock", "image": "img/tsla.png",
             "tokenized_market_data": {
                 "current_price": 400.0, "price_change_percentage_24h": 0.5,
                 "market_cap": 10**9}},
        ]

    def onchain_trending_pools(self, page=1):
        if page > 1:
            return {"data": []}
        return {"data": [
            {"attributes": {"name": "DEEP / SOL", "reserve_in_usd": "500000",
                            "base_token_price_usd": "2.0",
                            "price_change_percentage": {"h24": "3.0"}},
             "relationships": {"base_token": {"data": {
                 "id": "solana_MintDeep1111111111111111111111111111111111"}}}},
            {"attributes": {"name": "THIN / SOL", "reserve_in_usd": "500",
                            "base_token_price_usd": "0.1",
                            "price_change_percentage": {"h24": "0.0"}},
             "relationships": {"base_token": {"data": {
                 "id": "solana_MintThin1111111111111111111111111111111111"}}}},
        ]}

    def onchain_token(self, address):
        data = {
            "MintDeep1111111111111111111111111111111111": {
                "name": "Deep Token", "symbol": "deep",
                "image_url": "img/deep.png", "price_usd": "2.0",
                "total_reserve_in_usd": "500000"},
            "MintThin1111111111111111111111111111111111": {
                "name": "Thin Token", "symbol": "thin",
                "image_url": "img/thin.png", "price_usd": "0.1",
                "total_reserve_in_usd": "500"},
        }[address]
        return {"data": {"attributes": data}}


class TestCatalogBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = str(Path(self.tmp.name) / "t.db")
        self.counts = catalog.build_catalog(
            FakeClient(), db_path=self.db, onchain_pages=1
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_counts_per_type(self):
        by = self.counts["by_type"]
        self.assertEqual(by["crypto"], {"total": 2, "priceable": 2})
        # tesla (priced) + obscure-etf (registered, unpriced)
        self.assertEqual(by["stock"], {"total": 2, "priceable": 1})
        self.assertEqual(by["solana-token"], {"total": 2, "priceable": 1})
        self.assertEqual(self.counts["total_assets"], 6)

    def test_thin_pool_not_priceable(self):
        hits = catalog.search_catalog("thin", db_path=self.db,
                                      priceable_only=False)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]["type"], "solana-token")
        # ...and it is excluded from the default (draftable) search
        self.assertEqual(catalog.search_catalog("thin", db_path=self.db), [])

    def test_search_shape_and_tags(self):
        hits = catalog.search_catalog("tesla", db_path=self.db)
        self.assertEqual(len(hits), 1)
        hit = hits[0]
        self.assertEqual(
            set(hit), {"id", "name", "symbol", "image", "price",
                       "change_24h_pct", "type"})
        self.assertEqual(hit["id"], "cg:tesla")
        self.assertEqual(hit["type"], "stock")
        self.assertEqual(hit["price"], 400.0)
        self.assertEqual(hit["symbol"], "TSLA")


if __name__ == "__main__":
    unittest.main()
