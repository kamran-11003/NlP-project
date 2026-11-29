"""Build a small database the system has never seen, to test that nothing depends on Olist.

    python eval/make_unseen_db.py      # writes data/samples/retail_pk.db

A retail chain in Pakistan with deliberately hard, legacy-style naming: cryptic table and column
names (tbl_br, txn_hdr, sal_amt), codes instead of words (pay_md = CSH / CRD / JZC), and NO declared
foreign keys, so joins must be inferred. Fixed random seed, so the gold answers are reproducible.
"""
import random
import sqlite3
from datetime import date, timedelta
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "data" / "samples" / "retail_pk.db"

CITIES = ["Lahore", "Karachi", "Islamabad", "Faisalabad", "Rawalpindi", "Multan", "Peshawar"]
ITEMS = [("rice basmati 5kg", "grocery"), ("cooking oil 3l", "grocery"), ("tea 950g", "grocery"),
         ("shampoo 400ml", "personal care"), ("toothpaste", "personal care"), ("soap pack", "personal care"),
         ("lawn suit", "clothing"), ("kurta", "clothing"), ("school bag", "stationery"),
         ("notebook pack", "stationery"), ("ceiling fan", "electronics"), ("led bulb", "electronics")]


def build():
    rnd = random.Random(42)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.unlink(missing_ok=True)
    db = sqlite3.connect(OUT)
    db.executescript("""
        CREATE TABLE tbl_br (br_cd TEXT, br_nm TEXT, cty TEXT, opn_dt TEXT);
        CREATE TABLE emp_mst (emp_no INTEGER, emp_nm TEXT, br_cd TEXT, desig TEXT, sal_amt REAL, doj TEXT);
        CREATE TABLE itm_mst (itm_cd TEXT, itm_desc TEXT, ctg TEXT, unit_prc REAL);
        CREATE TABLE txn_hdr (txn_id INTEGER, br_cd TEXT, cust_ref TEXT, txn_dt TEXT, pay_md TEXT, tot_amt REAL);
        CREATE TABLE txn_dtl (txn_id INTEGER, itm_cd TEXT, qty INTEGER, line_amt REAL);
    """)
    branches = []
    for i in range(18):
        city = CITIES[i % len(CITIES)] if i < 14 else rnd.choice(CITIES[:3])
        branches.append((f"BR{i + 1:02d}", f"{city} {['Mall', 'Centre', 'Bazaar', 'Plaza'][i % 4]} {i + 1}",
                         city, str(date(2019, 1, 1) + timedelta(days=rnd.randint(0, 1500)))))
    db.executemany("INSERT INTO tbl_br VALUES (?,?,?,?)", branches)

    first = ["Ali", "Ahmed", "Fatima", "Ayesha", "Usman", "Hamza", "Zainab", "Bilal", "Sana", "Omar"]
    last = ["Khan", "Malik", "Butt", "Sheikh", "Qureshi", "Chaudhry", "Raza", "Iqbal"]
    emps = []
    for n in range(1, 121):
        desig = rnd.choices(["cashier", "sales associate", "store manager", "stock keeper"], [4, 5, 1, 2])[0]
        base = {"cashier": 45000, "sales associate": 40000, "store manager": 120000, "stock keeper": 38000}[desig]
        emps.append((1000 + n, f"{rnd.choice(first)} {rnd.choice(last)}", rnd.choice(branches)[0], desig,
                     round(base * rnd.uniform(0.9, 1.3), -2), str(date(2018, 1, 1) + timedelta(days=rnd.randint(0, 2500)))))
    db.executemany("INSERT INTO emp_mst VALUES (?,?,?,?,?,?)", emps)

    items = [(f"I{k + 1:03d}", d, c, round(rnd.uniform(150, 9000), 0)) for k, (d, c) in enumerate(ITEMS)]
    db.executemany("INSERT INTO itm_mst VALUES (?,?,?,?)", items)

    hdr, dtl = [], []
    for t in range(1, 4001):
        day = date(2024, 1, 1) + timedelta(days=rnd.randint(0, 729))
        lines = rnd.sample(items, rnd.randint(1, 4))
        total = 0.0
        for code, _, _, price in lines:
            q = rnd.randint(1, 5)
            dtl.append((t, code, q, q * price))
            total += q * price
        hdr.append((t, rnd.choice(branches)[0], f"C{rnd.randint(1, 900):04d}", str(day),
                    rnd.choices(["CSH", "CRD", "JZC"], [5, 3, 2])[0], round(total, 2)))
    db.executemany("INSERT INTO txn_hdr VALUES (?,?,?,?,?,?)", hdr)
    db.executemany("INSERT INTO txn_dtl VALUES (?,?,?,?)", dtl)
    db.commit()
    db.close()
    print(f"Wrote {OUT}")


if __name__ == "__main__":
    build()
