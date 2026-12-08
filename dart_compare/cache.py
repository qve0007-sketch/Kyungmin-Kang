from contextlib import closing, contextmanager
import json
from pathlib import Path
import sqlite3


class ReportCache:
    def __init__(self, directory: Path):
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "dart.sqlite"
        with self.connect() as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS metadata (
                    name TEXT PRIMARY KEY, value REAL NOT NULL
                );
                CREATE TABLE IF NOT EXISTS companies (
                    stock TEXT PRIMARY KEY, name TEXT NOT NULL, corp_code TEXT NOT NULL
                );
            """)
            db.execute("BEGIN IMMEDIATE")
            columns = {column["name"] for column in db.execute("PRAGMA table_info(filings)")}
            legacy = columns and "report_code" not in columns
            if legacy:
                db.execute("ALTER TABLE facts RENAME TO annual_facts")
                db.execute("ALTER TABLE filings RENAME TO annual_filings")
            db.execute("""
                CREATE TABLE IF NOT EXISTS filings (
                    corp_code TEXT NOT NULL, year INTEGER NOT NULL, report_code TEXT NOT NULL, receipt TEXT NOT NULL,
                    archive BLOB, parser_version INTEGER, labels TEXT,
                    PRIMARY KEY (corp_code, year, report_code)
                )
            """)
            db.execute("""
                CREATE TABLE IF NOT EXISTS facts (
                    corp_code TEXT NOT NULL, year INTEGER NOT NULL, report_code TEXT NOT NULL, position INTEGER NOT NULL,
                    concept TEXT NOT NULL, period_type TEXT NOT NULL, start_date TEXT, end_date TEXT,
                    dims TEXT NOT NULL, amount TEXT, decimals TEXT, details TEXT NOT NULL,
                    PRIMARY KEY (corp_code, year, report_code, position),
                    FOREIGN KEY (corp_code, year, report_code) REFERENCES filings (corp_code, year, report_code)
                )
            """)
            if legacy:
                db.execute("""
                    INSERT INTO filings
                    SELECT corp_code, year, '11011', receipt, archive, parser_version, labels FROM annual_filings
                """)
                db.execute("""
                    INSERT INTO facts
                    SELECT corp_code, year, '11011', position, concept, period_type, start_date, end_date,
                           dims, amount, decimals, details FROM annual_facts
                """)
                db.execute("DROP TABLE annual_facts")
                db.execute("DROP TABLE annual_filings")

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.path, timeout=20)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            yield db

    def companies(self):
        with self.connect() as db:
            downloaded = db.execute(
                "SELECT value FROM metadata WHERE name='companies_downloaded'"
            ).fetchone()
            items = {row["stock"]: dict(row) for row in db.execute("SELECT stock, name, corp_code FROM companies")}
        return items, downloaded["value"] if downloaded else 0

    def save_companies(self, companies, downloaded):
        with self.connect() as db:
            db.execute("DELETE FROM companies")
            db.executemany(
                "INSERT INTO companies VALUES (:stock, :name, :corp_code)", companies.values()
            )
            db.execute("INSERT OR REPLACE INTO metadata VALUES ('companies_downloaded', ?)", (downloaded,))

    def filing(self, key):
        with self.connect() as db:
            return db.execute(
                "SELECT receipt, parser_version, labels FROM filings WHERE corp_code=? AND year=? AND report_code=?", key
            ).fetchone()

    def save_receipt(self, key, receipt, archive=None):
        with self.connect() as db:
            db.execute(
                "INSERT INTO filings (corp_code, year, report_code, receipt, archive) VALUES (?, ?, ?, ?, ?)",
                (*key, receipt, archive),
            )

    def archive(self, key):
        with self.connect() as db:
            return db.execute(
                "SELECT archive FROM filings WHERE corp_code=? AND year=? AND report_code=?", key
            ).fetchone()["archive"]

    def save_archive(self, key, data):
        with self.connect() as db:
            db.execute("UPDATE filings SET archive=? WHERE corp_code=? AND year=? AND report_code=?", (data, *key))

    def facts(self, key, company):
        with self.connect() as db:
            return [
                decode_fact(row, company) for row in db.execute(
                    "SELECT concept, period_type, start_date, end_date, dims, amount, decimals, details "
                    "FROM facts WHERE corp_code=? AND year=? AND report_code=? ORDER BY position", key
                )
            ]

    def save_facts(self, key, result, version):
        with self.connect() as db:
            db.execute("DELETE FROM facts WHERE corp_code=? AND year=? AND report_code=?", key)
            db.executemany(
                "INSERT INTO facts VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (encode_fact(key, index, fact) for index, fact in enumerate(result["facts"])),
            )
            db.execute(
                "UPDATE filings SET parser_version=?, labels=? WHERE corp_code=? AND year=? AND report_code=?",
                (version, stringify(result["labels"]), *key),
            )


def stringify(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


CORE_FIELDS = ("concept", "period_type", "start_date", "end_date", "dims", "amount", "decimals")


def encode_fact(key, index, fact):
    core = [stringify(fact[field]) if field == "dims" else fact[field] for field in CORE_FIELDS]
    details = {field: value for field, value in fact.items() if field not in (*CORE_FIELDS, "company", "stock")}
    return (*key, index, *core, stringify(details))


def decode_fact(row, company):
    fields = dict(row)
    details = json.loads(fields.pop("details"))
    fields["dims"] = json.loads(fields["dims"])
    return {"company": company["name"], "stock": company["stock"], **fields, **details}
