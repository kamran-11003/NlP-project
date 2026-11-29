import pytest

from analyst.correction import DomainCorrector
from analyst.profiler import profile_source, table_card
from analyst.sources import DataSource, load_csvs_into_upload_db


def test_profile_unseen_db(shop_db):
    prof = profile_source(DataSource("shop", shop_db), use_cache=False)
    t = prof["tables"]
    assert set(t) == {"customers", "orders"}
    assert t["orders"]["rows"] == 300
    cols = {c["name"]: c for c in t["customers"]["columns"]}
    assert cols["city"]["kind"] == "category" and "Curitiba" in cols["city"]["values"]
    assert {c["name"]: c for c in t["orders"]["columns"]}["order_date"]["kind"] == "date"
    # relationship inferred from names only (no FOREIGN KEY declared)
    links = [(f["col"], f["ref_table"], f["ref_col"]) for f in t["customers"]["fks"] + t["orders"]["fks"]]
    assert ("customer_id", "customers", "id") in links or ("id", "orders", "customer_id") in links
    assert "TABLE orders (300 rows)" in table_card("orders", t["orders"])


def test_legacy_code_columns_are_joined(tmp_path):
    """Cryptic legacy names (tbl_br.br_cd <-> emp_mst.br_cd) with no declared keys still get a join."""
    import sqlite3
    path = tmp_path / "legacy.db"
    con = sqlite3.connect(path)
    con.executescript("""CREATE TABLE tbl_br (br_cd TEXT, cty TEXT);
                         CREATE TABLE emp_mst (emp_no INTEGER, br_cd TEXT, sal_amt REAL);
                         INSERT INTO tbl_br VALUES ('BR01', 'Lahore'), ('BR02', 'Karachi');
                         INSERT INTO emp_mst VALUES (1, 'BR01', 50000), (2, 'BR02', 60000);""")
    con.close()
    t = profile_source(DataSource("legacy", f"sqlite:///{path.as_posix()}"), use_cache=False)["tables"]
    links = {(f["col"], f["ref_table"]) for f in t["emp_mst"]["fks"]} | {(f["col"], f["ref_table"]) for f in t["tbl_br"]["fks"]}
    assert ("br_cd", "tbl_br") in links or ("br_cd", "emp_mst") in links


def test_connection_is_read_only(shop_db):
    src = DataSource("shop", shop_db)
    assert len(src.run("SELECT * FROM customers")) == 40
    with pytest.raises(Exception):
        src.run("DELETE FROM customers")
    assert len(src.run("SELECT * FROM customers")) == 40


def test_correction_on_unseen_db(shop_db):
    c = DomainCorrector([profile_source(DataSource("shop", shop_db), use_cache=False)])
    r = c.correct("total amount for customers in kuritiba and florian opolis")
    assert "Curitiba" in r.corrected and "Florianopolis" in r.corrected
    # ordinary English words are never changed
    assert c.correct("what was the average score sold last month").corrections == []


def test_csv_upload(tmp_path, monkeypatch):
    from analyst import config
    monkeypatch.setattr(config, "UPLOAD_DB", tmp_path / "uploads.db")
    names = load_csvs_into_upload_db([("Brazil States.csv", b"State Code,Region\nSP,Southeast\nRJ,Southeast\n")])
    assert names == ["brazil_states"]
    src = DataSource("uploads", f"sqlite:///{(tmp_path / 'uploads.db').as_posix()}")
    assert list(src.run("SELECT * FROM brazil_states").columns) == ["state_code", "region"]
