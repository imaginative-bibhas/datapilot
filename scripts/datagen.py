"""Generate synthetic ShopNova retail data (bronze input) with deliberate data-quality issues.

ShopNova is a fictional Indian e-commerce company. Output goes to data/raw/*.csv.
Everything is seeded, so every run produces identical data. That matters later:
the Phase 7 evals compare agent answers against known-correct results.

Deliberate issues (what silver has to clean, and what the DQ agent can find later):
  customers   : duplicate IDs (updates), blank IDs, messy email case/spaces,
                mixed date formats, missing region
  products    : prices stored as text like "₹1,299.00", category casing/spaces
  orders      : duplicate orders, blank/unknown customer IDs, status casing,
                a second timestamp format
  order_items : negative quantities, unknown product IDs
Built-in incident: Marketplace orders for 2026-11-18 are missing (ingest failed on
schema drift - see data/logs). The SQL agent should see the dip and the Ops agent
should explain it.
"""
from __future__ import annotations

import csv
import math
import random
from datetime import date, datetime, timedelta
from pathlib import Path

from faker import Faker

SEED = 42
START = date(2025, 1, 1)
END = date(2026, 12, 13)
MISSING_DAY = date(2026, 11, 18)

N_CUSTOMERS = 5_000
N_PRODUCTS = 300
N_ORDERS = 60_000

REGIONS = {
    "North": [("Delhi", "Delhi"), ("Chandigarh", "Chandigarh"), ("Lucknow", "Uttar Pradesh"), ("Jaipur", "Rajasthan")],
    "South": [("Bengaluru", "Karnataka"), ("Chennai", "Tamil Nadu"), ("Hyderabad", "Telangana"), ("Kochi", "Kerala")],
    "East": [("Kolkata", "West Bengal"), ("Bhubaneswar", "Odisha"), ("Patna", "Bihar"), ("Guwahati", "Assam")],
    "West": [("Mumbai", "Maharashtra"), ("Pune", "Maharashtra"), ("Ahmedabad", "Gujarat"), ("Panaji", "Goa")],
}
REGION_WEIGHT = {"North": 0.28, "South": 0.30, "East": 0.17, "West": 0.25}
CATEGORIES = {
    "Electronics": (["Mobiles", "Laptops", "Audio", "Accessories"], (499, 89_999)),
    "Fashion": (["Men", "Women", "Kids", "Footwear"], (299, 7_999)),
    "Home & Kitchen": (["Cookware", "Furniture", "Decor", "Appliances"], (199, 34_999)),
    "Beauty": (["Skincare", "Haircare", "Makeup", "Fragrance"], (149, 4_999)),
    "Grocery": (["Staples", "Snacks", "Beverages", "Personal Care"], (49, 1_999)),
    "Sports": (["Fitness", "Outdoor", "Cycling", "Team Sports"], (299, 24_999)),
}
BRANDS = ["Nova", "Zenith", "Aurora", "Kriti", "UrbanEdge", "Sakura", "Vayu", "Trident", "Lotus", "Pinnacle"]
MODELS = ["Lite", "Pro", "Max", "Neo", "Plus", "Classic", "Air", "Prime"]
CHANNELS = [("Web", 0.35), ("Mobile App", 0.40), ("Marketplace", 0.18), ("Store", 0.07)]
SEGMENTS = [("Regular", 0.70), ("Premium", 0.20), ("Corporate", 0.10)]
STATUSES = [("DELIVERED", 0.82), ("SHIPPED", 0.05), ("CANCELLED", 0.07), ("RETURNED", 0.06)]
PAYMENTS = [("UPI", 0.45), ("Card", 0.25), ("COD", 0.15), ("NetBanking", 0.08), ("Wallet", 0.07)]
EMAIL_DOMAINS = ["gmail.com", "yahoo.co.in", "outlook.com", "rediffmail.com"]
# Festive season (Diwali) spike in Oct/Nov
MONTH_WEIGHT = {1: 0.90, 2: 0.85, 3: 0.95, 4: 0.90, 5: 0.95, 6: 0.90,
                7: 1.00, 8: 1.05, 9: 1.10, 10: 1.60, 11: 1.50, 12: 1.20}


def pick(rng: random.Random, pairs):
    values, weights = zip(*pairs)
    return rng.choices(values, weights=weights, k=1)[0]


def ingest_ts(rng: random.Random, day: date, extra_days: int = 0) -> str:
    ts = datetime.combine(day + timedelta(days=1 + extra_days), datetime.min.time())
    return (ts + timedelta(hours=2, minutes=rng.randint(0, 59), seconds=rng.randint(0, 59))).isoformat(sep=" ")


def write_csv(path: Path, rows: list[dict]) -> int:
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    return len(rows)


def make_customers(rng: random.Random, fake: Faker):
    clean, rows = [], []
    first_signup = date(2023, 1, 1)
    for i in range(1, N_CUSTOMERS + 1):
        region = pick(rng, REGION_WEIGHT.items())
        city, state = rng.choice(REGIONS[region])
        first, last = fake.first_name(), fake.last_name()
        if rng.random() < 0.6:
            signup = first_signup + timedelta(days=rng.randint(0, (START - first_signup).days))
        else:
            signup = START + timedelta(days=rng.randint(0, (END - START).days - 30))
        cust = {
            "customer_id": f"C{i:05d}",
            "first_name": first,
            "last_name": last,
            "email": f"{first}.{last}{rng.randint(1, 999)}@{rng.choice(EMAIL_DOMAINS)}".lower(),
            "phone": fake.phone_number(),
            "city": city,
            "state": state,
            "region": region,
            "segment": pick(rng, SEGMENTS),
            "signup_date": signup.isoformat(),
            "_ingest_ts": ingest_ts(rng, signup),
            "_source_file": "crm/customers_export.csv",
        }
        clean.append({"id": cust["customer_id"], "signup": signup, "region": region})
        raw = dict(cust)
        if rng.random() < 0.05:
            raw["email"] = f"  {raw['email'].upper()} "
        if rng.random() < 0.10:
            raw["signup_date"] = signup.strftime("%d/%m/%Y")
        if rng.random() < 0.01:
            raw["region"] = ""
        rows.append(raw)

    # ~1% re-sent records with a later ingest time (customer upgraded to Premium)
    for c in rng.sample(rows, k=N_CUSTOMERS // 100):
        upd = dict(c)
        upd["segment"] = "Premium"
        upd["_ingest_ts"] = "2026-06-01 02:15:00"
        rows.append(upd)
    # Partner-portal records arriving without an ID
    for c in rng.sample(rows, k=15):
        bad = dict(c)
        bad["customer_id"] = ""
        rows.append(bad)
    return clean, rows


def make_products(rng: random.Random):
    clean, rows = [], []
    for i in range(1, N_PRODUCTS + 1):
        category = rng.choice(list(CATEGORIES))
        subs, (lo, hi) = CATEGORIES[category]
        sub = rng.choice(subs)
        brand = rng.choice(BRANDS)
        price = max(lo, round(math.exp(rng.uniform(math.log(lo), math.log(hi))), -1) - 1)
        cost = round(price * rng.uniform(0.55, 0.80), 2)
        prod = {
            "product_id": f"P{i:04d}",
            "product_name": f"{brand} {sub} {rng.choice(MODELS)} {rng.randint(1, 99)}",
            "category": category,
            "sub_category": sub,
            "brand": brand,
            "unit_price": f"{price:.2f}",
            "unit_cost": f"{cost:.2f}",
            "is_active": "Y" if rng.random() < 0.95 else "N",
            "_ingest_ts": "2024-12-31 02:05:00",
            "_source_file": "vendor/products_catalog.csv",
        }
        clean.append({"id": prod["product_id"], "price": price, "category": category})
        raw = dict(prod)
        if rng.random() < 0.03:
            raw["unit_price"] = f"₹{price:,.2f}"
        if rng.random() < 0.04:
            raw["category"] = f"{category.lower()} "
        rows.append(raw)
    return clean, rows


def make_orders(rng: random.Random, customers, products):
    days = [START + timedelta(days=d) for d in range((END - START).days + 1)]
    total = len(days)
    weights = [MONTH_WEIGHT[d.month] * (1 + 0.25 * i / total) * (1.15 if d.weekday() >= 5 else 1.0)
               for i, d in enumerate(days)]
    order_days = sorted(rng.choices(days, weights=weights, k=N_ORDERS))

    orders, items = [], []
    order_no = item_no = 0
    for day in order_days:
        channel = pick(rng, CHANNELS)
        if day == MISSING_DAY and channel == "Marketplace":
            continue  # never ingested: schema-drift failure on this day
        order_no += 1
        order_id = f"O{order_no:07d}"

        cust = rng.choice(customers)
        for _ in range(5):  # prefer a customer who had already signed up
            if cust["signup"] <= day:
                break
            cust = rng.choice(customers)

        status = "SHIPPED" if (END - day).days < 4 else pick(rng, STATUSES)
        ts = datetime.combine(day, datetime.min.time()) + timedelta(seconds=rng.randint(6 * 3600, 86_399))
        order = {
            "order_id": order_id,
            "customer_id": cust["id"],
            "order_ts": ts.isoformat(sep=" "),
            "channel": channel,
            "status": status,
            "payment_method": pick(rng, PAYMENTS),
            "_ingest_ts": ingest_ts(rng, day),
            "_source_file": f"{channel.lower().replace(' ', '_')}/orders/dt={day.isoformat()}",
        }
        r = rng.random()
        if r < 0.003:
            order["customer_id"] = ""
        elif r < 0.004:
            order["customer_id"] = "C99999"
        if rng.random() < 0.05:
            order["status"] = status.lower() if rng.random() < 0.5 else f" {status.title()} "
        if rng.random() < 0.03:
            order["order_ts"] = ts.strftime("%Y/%m/%d %H:%M")
        orders.append(order)
        if rng.random() < 0.005:  # duplicate delivery of the same order
            dup = dict(order)
            dup["_ingest_ts"] = ingest_ts(rng, day, extra_days=1)
            orders.append(dup)

        festive = day.month in (10, 11)
        n_items = rng.choices([1, 2, 3, 4], weights=[55, 25, 13, 7])[0]
        for prod in rng.sample(products, k=n_items):
            item_no += 1
            discount = rng.choice([0, 0, 0, 5, 10, 15, 20, 25] if festive else [0, 0, 0, 0, 5, 10])
            item = {
                "order_item_id": f"I{item_no:08d}",
                "order_id": order_id,
                "product_id": prod["id"],
                "quantity": str(rng.choices([1, 2, 3], weights=[75, 18, 7])[0]),
                "unit_price": f"{prod['price']:.2f}",
                "discount_pct": str(discount),
                "_ingest_ts": order["_ingest_ts"],
                "_source_file": order["_source_file"],
            }
            r = rng.random()
            if r < 0.002:
                item["quantity"] = str(-int(item["quantity"]))
            elif r < 0.003:
                item["product_id"] = "P9999"
            items.append(item)
    return orders, items


def generate(out_dir: Path) -> dict[str, int]:
    rng = random.Random(SEED)
    fake = Faker("en_IN")
    Faker.seed(SEED)
    out_dir.mkdir(parents=True, exist_ok=True)

    customers, customer_rows = make_customers(rng, fake)
    products, product_rows = make_products(rng)
    order_rows, item_rows = make_orders(rng, customers, products)
    return {
        "customers.csv": write_csv(out_dir / "customers.csv", customer_rows),
        "products.csv": write_csv(out_dir / "products.csv", product_rows),
        "orders.csv": write_csv(out_dir / "orders.csv", order_rows),
        "order_items.csv": write_csv(out_dir / "order_items.csv", item_rows),
    }


if __name__ == "__main__":
    for name, n in generate(Path(__file__).resolve().parents[1] / "data" / "raw").items():
        print(f"{name:16} {n:>8,} rows")
