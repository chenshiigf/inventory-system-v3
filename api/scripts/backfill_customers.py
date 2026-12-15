"""Idempotent CLI to backfill customer_id and outbound_date from historical OUT remarks."""

from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
import re
import sqlite3
import sys

from sqlalchemy.engine import make_url

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.config import Settings  # noqa: E402

BEIJING = timezone(timedelta(hours=8))

CANON_MAP = {
    "bato": "bato",
    "kld潮州": "KLD",
    "kld佛山": "KLD",
    "kld": "KLD",
    "bb88": "BB88",
    "dasro": "DASRO",
    "rkez": "RKEZ",
    "sr": "SR",
}

APPROVED_2A_CUSTOMERS = {
    "月光",
    "龙微",
    "崔",
    "初昊",
    "吉赞",
    "bb88",
    "苒崖",
    "南美奔佳",
    "马来西亚",
    "喜犇",
    "阿水",
    "sr",
    "煮鸡蛋",
}

APPROVED_2B_CUSTOMERS = {
    "kld",
    "鑫业",
    "冠若",
    "苏莱富",
    "皮尔玛丽",
    "曾宪清",
    "凯伊曼",
    "星辉行",
    "国宝女婿",
    "马来西亚",
}

KNOWN_PART1_CUSTOMERS = {
    "小孔", "佳禾", "信大", "信凯", "尊朋", "艳阳春", "bato", "扎龙", "高凯",
    "奔能", "小伙", "方夏", "曾宪清", "月光", "意顺", "概伟", "南非", "马来西亚",
    "初昊", "龙微", "马小春", "星辉行", "炳哒", "忽莘", "向辉", "阁莱帝", "崔",
    "bb88", "吉赞", "小纪", "普帝", "印度tj", "苒崖", "南美奔佳", "爱家", "沙鹰",
    "冠若", "喜犇", "鑫业", "盛而", "sr", "dasro", "马强", "南美潘烨", "rkez",
    "阿水", "亚多",
}

SKIP_2D_REMARKS = {"入仓错误", "FS-0295", "义15", "粉4黄4"}
SUFFIX_RE = re.compile(r"[-*，,：:]|少减|装柜|欠|出|\d+箱|\d+\*\d+")


@dataclass(frozen=True)
class ClassificationResult:
    customer_name: str | None
    outbound_date: str | None
    bucket: str
    known: bool


def canonical_name(name: str) -> str:
    collapsed = re.sub(r"\s+", " ", name.strip())
    return CANON_MAP.get(collapsed.lower(), collapsed)


def _to_beijing_date(dt_str: str) -> date:
    cleaned = dt_str.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(BEIJING).date()


def _infer_date(month: int, day: int, bj_date: date) -> str | None:
    year = bj_date.year - 1 if month > bj_date.month + 1 else bj_date.year
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def classify_outbound_remark(remark: str, created_at: str) -> ClassificationResult:
    """Classify one non-empty OUT remark using the audited rules plus safe post-12/4 patterns."""
    stripped = remark.strip()
    if not stripped:
        return ClassificationResult(None, None, "blank", True)

    bj_date = _to_beijing_date(created_at)

    # 2C: Pure M.D date -> outbound_date only, customer NULL
    m_date_only = re.fullmatch(r"(\d{1,2})\.(\d{1,2})", stripped)
    if m_date_only:
        dt_str = _infer_date(int(m_date_only.group(1)), int(m_date_only.group(2)), bj_date)
        if dt_str is None:
            return ClassificationResult(None, None, "unknown_needs_review", False)
        return ClassificationResult(None, dt_str, "date_only", True)

    # 2D: 6个柜* -> 煮鸡蛋 (undated)
    if stripped.startswith("6个柜"):
        return ClassificationResult("煮鸡蛋", None, "approved_2d", True)

    # 2D: Audited non-customer remarks -> skip
    if stripped in SKIP_2D_REMARKS:
        return ClassificationResult(None, None, "skipped_non_customer", True)

    # Visual outbound remark: "客户：<name> ..."
    m_visual = re.match(r"^\s*客户[：:]\s*([^\s，,]+)", stripped)
    if m_visual:
        cname = canonical_name(m_visual.group(1))
        if cname:
            return ClassificationResult(cname, None, "visual_outbound", False)

    # Part 1 (clean M.D + customer) & Part 2A (approved suffixed M.D + customer)
    m_std = re.match(r"^\s*(\d{1,2})\.(\d{1,2})\s*(.+?)\s*$", remark, flags=re.DOTALL)
    if m_std:
        dt_str = _infer_date(int(m_std.group(1)), int(m_std.group(2)), bj_date)
        if dt_str is None:
            return ClassificationResult(None, None, "unknown_needs_review", False)

        rest = re.sub(r"\s+", " ", m_std.group(3).strip())
        if not SUFFIX_RE.search(rest) and (
            not re.search(r"\d+$", rest) or rest.upper() == "BB88"
        ):
            cname = canonical_name(rest)
            return ClassificationResult(
                cname,
                dt_str,
                "standard",
                cname.lower() in KNOWN_PART1_CUSTOMERS,
            )

        if "SR装柜" in rest or rest.upper().startswith("SR"):
            return ClassificationResult("SR", dt_str, "approved_2a", True)
        if "煮鸡蛋" in rest:
            return ClassificationResult("煮鸡蛋", dt_str, "approved_2a", True)

        prefix = re.split(
            r"[-*，,：:]|少减|装柜|欠|(?<!\S)出\d+|\d+箱|\d+\*\d+", rest
        )[0].strip()
        prefix = re.sub(r"(?:少减|装柜)$", "", prefix).strip()
        cname = canonical_name(prefix)
        if cname and cname.lower() in APPROVED_2A_CUSTOMERS:
            return ClassificationResult(cname, dt_str, "approved_2a", True)

        return ClassificationResult(None, None, "unknown_needs_review", False)

    # 2B: Audited undated customers (including KLD潮州 / kld佛山 / KLD -> KLD)
    raw_cust = canonical_name(re.split(r"[，,]", stripped)[0].strip())
    if raw_cust and raw_cust.lower() in APPROVED_2B_CUSTOMERS:
        return ClassificationResult(raw_cust, None, "approved_2b", True)

    return ClassificationResult(None, None, "unknown_needs_review", False)


def resolve_db_path(database_url: str) -> Path:
    parsed = make_url(database_url)
    if parsed.get_backend_name() != "sqlite" or not parsed.database:
        raise ValueError(f"Only file-based SQLite URLs are supported, got: {database_url}")
    return Path(parsed.database)


def run_backfill(*, db_path: Path, apply: bool) -> int:
    if not db_path.is_file():
        print(f"Database not found: {db_path}", file=sys.stderr)
        return 1

    now_str = datetime.now(timezone.utc).replace(tzinfo=None).strftime("%Y-%m-%d %H:%M:%S")
    uri_mode = "rw" if apply else "ro"
    con = sqlite3.connect(
        f"file:{db_path.as_posix()}?mode={uri_mode}",
        uri=True,
        isolation_level=None,
    )
    try:
        cur = con.cursor()
        tables = {
            row[0]
            for row in cur.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "customers" not in tables:
            print(
                "Missing 'customers' table. Run 'alembic upgrade head' before running backfill.",
                file=sys.stderr,
            )
            return 1

        if apply:
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("BEGIN IMMEDIATE")

        existing_customers = {
            row[1].lower(): row[0]
            for row in cur.execute("SELECT id, name FROM customers").fetchall()
        }

        total_out = cur.execute(
            "SELECT count(*) FROM inventory_movements WHERE movement_type='OUT'"
        ).fetchone()[0]
        pending_rows = cur.execute(
            "SELECT id, remark, created_at "
            "FROM inventory_movements "
            "WHERE movement_type='OUT' "
            "  AND customer_id IS NULL "
            "  AND outbound_date IS NULL "
            "  AND remark IS NOT NULL "
            "  AND trim(remark) != '' "
            "ORDER BY id ASC"
        ).fetchall()

        bucket_counts: Counter[str] = Counter()
        new_customers: list[str] = []
        planned_customers = dict(existing_customers)
        unknown_remarks: Counter[str] = Counter()
        newly_detected_remarks: Counter[tuple[str, str, str | None]] = Counter()
        updated_rows = 0

        for mv_id, remark, created_at in pending_rows:
            res = classify_outbound_remark(remark, created_at)
            bucket_counts[res.bucket] += 1

            if res.bucket == "unknown_needs_review":
                unknown_remarks[remark] += 1
                continue
            if not res.known and res.customer_name:
                newly_detected_remarks[(remark, res.customer_name, res.outbound_date)] += 1

            cid: int | None = None
            if res.customer_name is not None:
                key = res.customer_name.lower()
                cid = planned_customers.get(key)
                if cid is None:
                    new_customers.append(res.customer_name)
                    if apply:
                        cur.execute(
                            "INSERT INTO customers (name, remark, created_at, updated_at) "
                            "VALUES (?, NULL, ?, ?)",
                            (res.customer_name, now_str, now_str),
                        )
                        cid = cur.lastrowid
                        assert cid is not None
                    else:
                        cid = -len(new_customers)
                    planned_customers[key] = cid

            if (cid is not None or res.outbound_date is not None) and apply:
                cur.execute(
                    "UPDATE inventory_movements "
                    "SET customer_id = ?, outbound_date = ? "
                    "WHERE id = ?",
                    (cid, res.outbound_date, mv_id),
                )
            if cid is not None or res.outbound_date is not None:
                updated_rows += 1

        if apply:
            cur.execute("COMMIT")

        mode_label = "APPLY" if apply else "DRY-RUN (no changes written)"
        print(f"=== Customer Backfill [{mode_label}] ===")
        print(f"Database: {db_path}")
        print(f"Total OUT rows: {total_out}")
        print(f"Pending non-empty unattributed OUT rows scanned: {len(pending_rows)}")
        print(f"Rows {'updated' if apply else 'to update'}: {updated_rows}")
        print(f"New customers {'created' if apply else 'to create'}: {len(new_customers)}")
        if new_customers:
            print("  New customer names:", ", ".join(new_customers))
        print("Buckets:", dict(bucket_counts))

        if newly_detected_remarks:
            print("\nNewly detected post-checklist standard/visual remarks:")
            for (raw, cname, dt_str), cnt in newly_detected_remarks.most_common():
                print(f"  [{cnt}x] {raw!r} -> customer={cname!r}, outbound_date={dt_str}")

        if unknown_remarks:
            print(
                "\nSkipped unknown/non-standard remarks "
                "(left unattributed for manual review in UI):"
            )
            for raw, cnt in unknown_remarks.most_common():
                print(f"  [{cnt}x] {raw!r}")

        return 0
    except Exception:
        if apply and con.in_transaction:
            con.execute("ROLLBACK")
        raise
    finally:
        con.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Backfill customer_id and outbound_date from OUT movement remarks."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Write changes to the database (default is read-only dry-run).",
    )
    parser.add_argument("--data-dir", type=Path, default=None)
    parser.add_argument("--database-url", default=None)
    args = parser.parse_args(argv)

    base = Settings.from_env()
    data_dir = args.data_dir.expanduser().resolve() if args.data_dir else base.data_dir
    database_url = args.database_url or (
        f"sqlite:///{(data_dir / 'inventory.db').as_posix()}"
        if args.data_dir
        else base.database_url
    )
    return run_backfill(db_path=resolve_db_path(database_url), apply=args.apply)


if __name__ == "__main__":
    raise SystemExit(main())
