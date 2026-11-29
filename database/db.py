"""SQLite persistence, safe schema migration, and product deduplication for collector.db."""

from __future__ import annotations

import hashlib
import re
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse, urlunparse

from utils.exceptions import DatabaseOperationError, DuplicateProductError
from utils.paths import is_test_mode, validate_runtime_path_safety

# Matches Shopee product URL patterns such as:
# - https://shopee.co.id/Product-Name-i.123456.7890123
# - https://shopee.co.id/product/123456/7890123
# - https://affiliate.shopee.co.id/offer/product_offer/7890123
_SHOPEE_ITEM_RE_DOT = re.compile(r"-i\.(\d+)\.(\d+)(?:[/?#]|$)")
_SHOPEE_ITEM_RE_PATH = re.compile(r"/product/(\d+)/(\d+)(?:[/?#]|$)")
_SHOPEE_OFFER_RE_PATH = re.compile(r"/offer/product_offer/(\d+)(?:[/?#]|$)")


@dataclass
class ProductRecord:
    """Structured representation of a collected Shopee Affiliate product across Stages 1-4."""

    keyword: str
    product_title: str
    affiliate_link: str = ""
    screenshot_path: str = ""
    screenshot_drive_link: str = ""
    collected_at: str = ""
    status: str = ""
    product_id: str = ""
    collection_status: str = ""
    link_status: str = "pending"
    drive_file_id: str = ""
    drive_status: str = "pending"
    sheets_status: str = "pending"
    sync_error: str = ""
    id: int | None = None

    def __post_init__(self) -> None:
        if not self.collected_at:
            self.collected_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        # Synchronize legacy `status` and Stage 3 `collection_status` seamlessly
        if self.collection_status and not self.status:
            self.status = self.collection_status
        elif self.status and not self.collection_status:
            self.collection_status = self.status
        elif not self.status and not self.collection_status:
            self.status = "pending"
            self.collection_status = "pending"

        if self.affiliate_link and self.link_status == "pending":
            self.link_status = "verified"

        if self.screenshot_drive_link and self.drive_status == "pending":
            self.drive_status = "uploaded"

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "product_id": self.product_id,
            "keyword": self.keyword,
            "product_title": self.product_title,
            "affiliate_link": self.affiliate_link,
            "screenshot_path": self.screenshot_path,
            "screenshot_drive_link": self.screenshot_drive_link,
            "collected_at": self.collected_at,
            "status": self.status,
            "collection_status": self.collection_status,
            "link_status": self.link_status,
            "drive_file_id": self.drive_file_id,
            "drive_status": self.drive_status,
            "sheets_status": self.sheets_status,
            "sync_error": self.sync_error,
        }


def extract_product_identifier(url: str | None) -> str | None:
    """Extract canonical Shopee product identifier from URL if available."""
    if not url:
        return None
    cleaned = url.strip()
    match = _SHOPEE_ITEM_RE_DOT.search(cleaned) or _SHOPEE_ITEM_RE_PATH.search(cleaned)
    if match:
        shop_id, item_id = match.group(1), match.group(2)
        return f"shopee:{shop_id}:{item_id}"
    offer_match = _SHOPEE_OFFER_RE_PATH.search(cleaned)
    if offer_match:
        return f"shopee_offer:{offer_match.group(1)}"
    return None


def normalize_url(url: str | None) -> str:
    """Normalize a URL by stripping query fragments and trailing slashes."""
    if not url or not url.strip():
        return ""
    parsed = urlparse(url.strip())
    if not parsed.scheme or not parsed.netloc:
        return url.strip().lower()
    normalized_path = parsed.path.rstrip("/")
    return urlunparse(
        (parsed.scheme.lower(), parsed.netloc.lower(), normalized_path, "", "", "")
    )


def normalize_title(title: str) -> str:
    """Normalize product title for consistent deduplication comparison."""
    return " ".join(title.strip().lower().split())


def compute_dedup_keys(
    product_title: str,
    keyword: str = "",
    affiliate_link: str = "",
    source_url: str = "",
    product_identifier: str | None = None,
) -> list[str]:
    """Build deterministic deduplication keys from available product identifiers and data."""
    keys: list[str] = []

    explicit_id = (
        (product_identifier.strip() if product_identifier else "")
        or extract_product_identifier(source_url)
        or extract_product_identifier(affiliate_link)
    )
    if explicit_id:
        keys.append(f"id:{explicit_id.strip().lower()}")

    norm_aff = normalize_url(affiliate_link)
    if norm_aff:
        keys.append(f"aff:{norm_aff}")

    norm_src = normalize_url(source_url)
    if norm_src:
        keys.append(f"src:{norm_src}")

    norm_title = normalize_title(product_title)
    if norm_title:
        title_digest = hashlib.sha256(norm_title.encode("utf-8")).hexdigest()[:24]
        if keyword.strip():
            norm_kw = " ".join(keyword.strip().lower().split())
            keys.append(f"kw_title:{norm_kw}:{title_digest}")
        else:
            keys.append(f"title:{title_digest}")

    return list(dict.fromkeys(keys))


class ProductDatabase:
    """SQLite database manager for `products` table, safe migrations, and deduplication."""

    def __init__(
        self,
        db_path: Path,
        *,
        test_mode: bool | None = None,
        allowed_root_dir: Path | None = None,
    ) -> None:
        active_test_mode = is_test_mode(test_mode)
        self.test_mode = active_test_mode
        self.db_path = (
            validate_runtime_path_safety(
                db_path,
                test_mode=active_test_mode,
                allowed_root_dir=allowed_root_dir,
                context="db_path",
            )
            if active_test_mode
            else Path(db_path)
        )
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.initialize()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        try:
            conn = sqlite3.connect(self.db_path, timeout=15.0)
        except sqlite3.Error as exc:
            raise DatabaseOperationError(f"Gagal membuka database SQLite: {exc}") from exc

        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        conn.execute("PRAGMA busy_timeout = 15000;")
        try:
            yield conn
            conn.commit()
        except (DuplicateProductError, ValueError, DatabaseOperationError):
            conn.rollback()
            raise
        except sqlite3.Error as exc:
            conn.rollback()
            raise DatabaseOperationError(f"Kesalahan operasi SQLite: {exc}") from exc
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def initialize(self) -> None:
        """Create base tables if missing and apply non-destructive Stage 3 & Stage 4 migrations."""
        with self._connect() as conn:
            conn.execute("PRAGMA journal_mode = WAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS products (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    keyword TEXT NOT NULL,
                    product_title TEXT NOT NULL,
                    affiliate_link TEXT DEFAULT '',
                    screenshot_path TEXT DEFAULT '',
                    screenshot_drive_link TEXT DEFAULT '',
                    collected_at TEXT NOT NULL,
                    status TEXT NOT NULL
                );
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS product_dedup_keys (
                    dedup_key TEXT PRIMARY KEY,
                    product_id INTEGER NOT NULL,
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (product_id) REFERENCES products(id) ON DELETE CASCADE
                );
                """
            )

            self._apply_safe_migrations(conn)

            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_keyword ON products(keyword);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_status ON products(status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_collection_status ON products(collection_status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_link_status ON products(link_status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_product_id ON products(product_id);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_sheets_status ON products(sheets_status);"
            )
            conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_products_drive_status ON products(drive_status);"
            )

    @staticmethod
    def _apply_safe_migrations(conn: sqlite3.Connection) -> None:
        """Add Stage 3 and Stage 4 columns to existing databases without destroying prior rows."""
        existing_cols = {
            row["name"]
            for row in conn.execute("PRAGMA table_info(products);").fetchall()
        }

        if "product_id" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN product_id TEXT NOT NULL DEFAULT '';"
            )

        if "collection_status" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN collection_status TEXT NOT NULL DEFAULT 'pending';"
            )
            conn.execute(
                "UPDATE products SET collection_status = status WHERE status != '';"
            )

        if "link_status" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN link_status TEXT NOT NULL DEFAULT 'pending';"
            )
            conn.execute(
                """
                UPDATE products
                SET link_status = CASE
                    WHEN TRIM(affiliate_link) != '' THEN 'verified'
                    ELSE 'pending'
                END;
                """
            )

        # Stage 4 Google Drive & Sheets tracking columns
        if "drive_file_id" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN drive_file_id TEXT NOT NULL DEFAULT '';"
            )

        if "drive_status" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN drive_status TEXT NOT NULL DEFAULT 'pending';"
            )
            conn.execute(
                """
                UPDATE products
                SET drive_status = CASE
                    WHEN TRIM(screenshot_drive_link) != '' THEN 'uploaded'
                    ELSE 'pending'
                END;
                """
            )

        if "sheets_status" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN sheets_status TEXT NOT NULL DEFAULT 'pending';"
            )

        if "sync_error" not in existing_cols:
            conn.execute(
                "ALTER TABLE products ADD COLUMN sync_error TEXT NOT NULL DEFAULT '';"
            )

    def is_duplicate(
        self,
        product_title: str,
        keyword: str = "",
        affiliate_link: str = "",
        source_url: str = "",
        product_identifier: str | None = None,
    ) -> bool:
        """Return True if any deduplication key for this product already exists."""
        keys = compute_dedup_keys(
            product_title=product_title,
            keyword=keyword,
            affiliate_link=affiliate_link,
            source_url=source_url,
            product_identifier=product_identifier,
        )
        if not keys:
            return False

        placeholders = ",".join("?" for _ in keys)
        query = f"SELECT 1 FROM product_dedup_keys WHERE dedup_key IN ({placeholders}) LIMIT 1;"
        with self._connect() as conn:
            row = conn.execute(query, keys).fetchone()
            return row is not None

    def is_affiliate_link_assigned_elsewhere(
        self, affiliate_link: str, current_row_id: int | None = None
    ) -> bool:
        """Verify whether an affiliate short link is already bound to another product record."""
        norm_aff = normalize_url(affiliate_link)
        if not norm_aff:
            return False

        dedup_key = f"aff:{norm_aff}"
        with self._connect() as conn:
            if current_row_id is None:
                row = conn.execute(
                    "SELECT product_id FROM product_dedup_keys WHERE dedup_key = ? LIMIT 1;",
                    (dedup_key,),
                ).fetchone()
            else:
                row = conn.execute(
                    "SELECT product_id FROM product_dedup_keys WHERE dedup_key = ? AND product_id != ? LIMIT 1;",
                    (dedup_key, current_row_id),
                ).fetchone()
            return row is not None

    def insert_product(
        self,
        record: ProductRecord,
        source_url: str = "",
        product_identifier: str | None = None,
    ) -> int:
        """Insert a product record atomically after checking for duplicates.

        Raises:
            DuplicateProductError: If the product already exists in collector.db.
        """
        if not record.product_title or not record.product_title.strip():
            raise ValueError("product_title tidak boleh kosong.")
        if not record.keyword or not record.keyword.strip():
            raise ValueError("keyword tidak boleh kosong.")

        effective_product_id = (
            product_identifier
            or record.product_id
            or extract_product_identifier(source_url)
            or extract_product_identifier(record.affiliate_link)
            or ""
        ).strip()
        record.product_id = effective_product_id

        keys = compute_dedup_keys(
            product_title=record.product_title,
            keyword=record.keyword,
            affiliate_link=record.affiliate_link,
            source_url=source_url,
            product_identifier=effective_product_id or None,
        )

        with self._connect() as conn:
            if keys:
                placeholders = ",".join("?" for _ in keys)
                existing = conn.execute(
                    f"SELECT product_id, dedup_key FROM product_dedup_keys WHERE dedup_key IN ({placeholders}) LIMIT 1;",
                    keys,
                ).fetchone()
                if existing is not None:
                    raise DuplicateProductError(
                        f"Produk duplikat terdeteksi ('{record.product_title}' cocok dengan ID #{existing['product_id']})."
                    )

            effective_collection_status = (
                record.collection_status.strip() or record.status.strip() or "collected"
            )
            effective_status = record.status.strip() or effective_collection_status

            cursor = conn.execute(
                """
                INSERT INTO products (
                    keyword,
                    product_title,
                    affiliate_link,
                    screenshot_path,
                    screenshot_drive_link,
                    collected_at,
                    status,
                    product_id,
                    collection_status,
                    link_status,
                    drive_file_id,
                    drive_status,
                    sheets_status,
                    sync_error
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?);
                """,
                (
                    record.keyword.strip(),
                    record.product_title.strip(),
                    record.affiliate_link.strip(),
                    record.screenshot_path.strip(),
                    record.screenshot_drive_link.strip(),
                    record.collected_at,
                    effective_status,
                    effective_product_id,
                    effective_collection_status,
                    record.link_status.strip() or "pending",
                    record.drive_file_id.strip(),
                    record.drive_status.strip() or "pending",
                    record.sheets_status.strip() or "pending",
                    record.sync_error.strip(),
                ),
            )
            row_id = int(cursor.lastrowid)
            record.id = row_id

            now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            for key in keys:
                conn.execute(
                    """
                    INSERT INTO product_dedup_keys (dedup_key, product_id, created_at)
                    VALUES (?, ?, ?);
                    """,
                    (key, row_id, now_str),
                )

            return row_id

    def update_product(
        self,
        product_id: int,
        *,
        affiliate_link: str | None = None,
        screenshot_path: str | None = None,
        screenshot_drive_link: str | None = None,
        status: str | None = None,
        collection_status: str | None = None,
        link_status: str | None = None,
        external_product_id: str | None = None,
        drive_file_id: str | None = None,
        drive_status: str | None = None,
        sheets_status: str | None = None,
        sync_error: str | None = None,
    ) -> None:
        """Update mutable fields of an existing product record and register new link dedup keys."""
        updates: list[str] = []
        params: list[object] = []

        if affiliate_link is not None:
            updates.append("affiliate_link = ?")
            params.append(affiliate_link.strip())
        if screenshot_path is not None:
            updates.append("screenshot_path = ?")
            params.append(screenshot_path.strip())
        if screenshot_drive_link is not None:
            updates.append("screenshot_drive_link = ?")
            params.append(screenshot_drive_link.strip())
        if collection_status is not None:
            updates.append("collection_status = ?")
            params.append(collection_status.strip())
            if status is None:
                updates.append("status = ?")
                params.append(collection_status.strip())
        if status is not None:
            updates.append("status = ?")
            params.append(status.strip())
            if collection_status is None:
                updates.append("collection_status = ?")
                params.append(status.strip())
        if link_status is not None:
            updates.append("link_status = ?")
            params.append(link_status.strip())
        if external_product_id is not None:
            updates.append("product_id = ?")
            params.append(external_product_id.strip())
        if drive_file_id is not None:
            updates.append("drive_file_id = ?")
            params.append(drive_file_id.strip())
        if drive_status is not None:
            updates.append("drive_status = ?")
            params.append(drive_status.strip())
        if sheets_status is not None:
            updates.append("sheets_status = ?")
            params.append(sheets_status.strip())
        if sync_error is not None:
            updates.append("sync_error = ?")
            params.append(sync_error.strip())

        if not updates:
            return

        params.append(product_id)
        with self._connect() as conn:
            conn.execute(
                f"UPDATE products SET {', '.join(updates)} WHERE id = ?;",
                params,
            )
            if link_status is not None and link_status.strip().lower() == "cancelled":
                conn.execute(
                    "DELETE FROM product_dedup_keys WHERE product_id = ?;",
                    (product_id,),
                )
            if affiliate_link and affiliate_link.strip():
                norm_aff = normalize_url(affiliate_link)
                if norm_aff:
                    conn.execute(
                        """
                        INSERT OR IGNORE INTO product_dedup_keys (dedup_key, product_id, created_at)
                        VALUES (?, ?, ?);
                        """,
                        (
                            f"aff:{norm_aff}",
                            product_id,
                            datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                        ),
                    )

    def get_product_by_id(self, product_id: int) -> ProductRecord | None:
        """Fetch a single product record by primary key."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM products WHERE id = ?;", (product_id,)
            ).fetchone()
            if row is None:
                return None
            return self._row_to_record(row)

    def get_products_by_ids(self, product_ids: list[int]) -> list[ProductRecord]:
        """Fetch multiple product records preserving order by ID."""
        if not product_ids:
            return []
        placeholders = ",".join("?" for _ in product_ids)
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM products WHERE id IN ({placeholders}) ORDER BY id ASC;",
                product_ids,
            ).fetchall()
            return [self._row_to_record(r) for r in rows]

    def list_products(
        self, keyword: str | None = None, status: str | None = None
    ) -> list[ProductRecord]:
        """List stored products with optional keyword and status filters."""
        clauses: list[str] = []
        params: list[object] = []
        if keyword is not None:
            clauses.append("LOWER(keyword) = LOWER(?)")
            params.append(keyword.strip())
        if status is not None:
            clauses.append("(status = ? OR collection_status = ?)")
            params.extend([status.strip(), status.strip()])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        query = f"SELECT * FROM products {where_sql} ORDER BY id ASC;"

        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    def list_unsynced_products(self, keyword: str | None = None) -> list[ProductRecord]:
        """Return collected products whose Google Drive or Sheets sync is pending or failed."""
        clauses = [
            "link_status != 'cancelled'",
            "(sheets_status IN ('pending', 'failed') OR (TRIM(screenshot_path) != '' AND drive_status IN ('pending', 'failed')))",
        ]
        params: list[object] = []
        if keyword is not None:
            clauses.append("LOWER(keyword) = LOWER(?)")
            params.append(keyword.strip())

        query = f"SELECT * FROM products WHERE {' AND '.join(clauses)} ORDER BY id ASC;"
        with self._connect() as conn:
            rows = conn.execute(query, params).fetchall()
            return [self._row_to_record(r) for r in rows]

    def count_products(self, keyword: str | None = None, status: str | None = None) -> int:
        """Return total count of products matching optional filters."""
        clauses: list[str] = []
        params: list[object] = []
        if keyword is not None:
            clauses.append("LOWER(keyword) = LOWER(?)")
            params.append(keyword.strip())
        if status is not None:
            clauses.append("(status = ? OR collection_status = ?)")
            params.extend([status.strip(), status.strip()])

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connect() as conn:
            row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM products {where_sql};", params
            ).fetchone()
            return int(row["cnt"]) if row else 0

    @staticmethod
    def _escape_like_pattern(raw_term: str) -> str:
        escaped = (
            raw_term.replace("\\", "\\\\")
            .replace("%", "\\%")
            .replace("_", "\\_")
        )
        return f"%{escaped}%"

    def query_products(
        self,
        *,
        search_query: str | None = None,
        keyword_filter: str | None = None,
        collection_status_filter: str | None = None,
        link_status_filter: str | None = None,
        has_affiliate_link: bool | None = None,
        newest_first: bool = True,
        limit: int | None = None,
        offset: int = 0,
    ) -> tuple[list[ProductRecord], int]:
        """Search, filter, and paginate stored products using parameterized SQLite queries."""
        clauses: list[str] = []
        params: list[object] = []

        if search_query is not None and search_query.strip():
            like_pat = self._escape_like_pattern(search_query.strip().lower())
            clauses.append(
                "("
                "LOWER(product_title) LIKE ? ESCAPE '\\' OR "
                "LOWER(product_id) LIKE ? ESCAPE '\\' OR "
                "LOWER(keyword) LIKE ? ESCAPE '\\'"
                ")"
            )
            params.extend([like_pat, like_pat, like_pat])

        if keyword_filter is not None and keyword_filter.strip():
            clauses.append("LOWER(keyword) = LOWER(?)")
            params.append(keyword_filter.strip())

        if collection_status_filter is not None and collection_status_filter.strip():
            st_val = collection_status_filter.strip()
            clauses.append(
                "(LOWER(collection_status) = LOWER(?) OR LOWER(status) = LOWER(?))"
            )
            params.extend([st_val, st_val])

        if link_status_filter is not None and link_status_filter.strip():
            clauses.append("LOWER(link_status) = LOWER(?)")
            params.append(link_status_filter.strip())

        if has_affiliate_link is True:
            clauses.append("TRIM(affiliate_link) != ''")
        elif has_affiliate_link is False:
            clauses.append("TRIM(affiliate_link) = ''")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        order_sql = "ORDER BY id DESC" if newest_first else "ORDER BY id ASC"

        with self._connect() as conn:
            count_row = conn.execute(
                f"SELECT COUNT(*) AS cnt FROM products {where_sql};",
                params,
            ).fetchone()
            total_matching = int(count_row["cnt"]) if count_row else 0

            if limit is not None and limit > 0:
                safe_offset = max(0, int(offset))
                page_params = [*params, int(limit), safe_offset]
                rows = conn.execute(
                    f"SELECT * FROM products {where_sql} {order_sql} LIMIT ? OFFSET ?;",
                    page_params,
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM products {where_sql} {order_sql};",
                    params,
                ).fetchall()

            return [self._row_to_record(r) for r in rows], total_matching

    def get_distinct_filter_options(self) -> dict[str, list[str]]:
        """Return actual distinct keywords, collection statuses, and link statuses in SQLite."""
        with self._connect() as conn:
            kw_rows = conn.execute(
                "SELECT DISTINCT TRIM(keyword) AS val FROM products "
                "WHERE TRIM(keyword) != '' ORDER BY LOWER(TRIM(keyword)) ASC;"
            ).fetchall()
            cs_rows = conn.execute(
                "SELECT DISTINCT TRIM(COALESCE(NULLIF(collection_status, ''), status)) AS val "
                "FROM products "
                "WHERE TRIM(COALESCE(NULLIF(collection_status, ''), status)) != '' "
                "ORDER BY LOWER(val) ASC;"
            ).fetchall()
            ls_rows = conn.execute(
                "SELECT DISTINCT TRIM(link_status) AS val FROM products "
                "WHERE TRIM(link_status) != '' ORDER BY LOWER(TRIM(link_status)) ASC;"
            ).fetchall()

        return {
            "keywords": [str(r["val"]) for r in kw_rows if r["val"]],
            "collection_statuses": [str(r["val"]) for r in cs_rows if r["val"]],
            "link_statuses": [str(r["val"]) for r in ls_rows if r["val"]],
        }

    def get_stored_source_url(self, product_row_id: int) -> str:
        """Retrieve normalized source URL recorded in `product_dedup_keys` if available."""
        with self._connect() as conn:
            row = conn.execute(
                "SELECT dedup_key FROM product_dedup_keys "
                "WHERE product_id = ? AND dedup_key LIKE 'src:%' LIMIT 1;",
                (int(product_row_id),),
            ).fetchone()
            if row is None:
                return ""
            raw_key = str(row["dedup_key"] or "")
            return raw_key[4:].strip() if raw_key.startswith("src:") else ""

    @staticmethod
    def _row_to_record(row: sqlite3.Row) -> ProductRecord:
        keys = set(row.keys())
        return ProductRecord(
            id=row["id"],
            product_id=(row["product_id"] or "") if "product_id" in keys else "",
            keyword=row["keyword"],
            product_title=row["product_title"],
            affiliate_link=row["affiliate_link"] or "",
            screenshot_path=row["screenshot_path"] or "",
            screenshot_drive_link=row["screenshot_drive_link"] or "",
            collected_at=row["collected_at"],
            status=row["status"],
            collection_status=(row["collection_status"] or row["status"])
            if "collection_status" in keys
            else row["status"],
            link_status=(row["link_status"] or "pending")
            if "link_status" in keys
            else "pending",
            drive_file_id=(row["drive_file_id"] or "") if "drive_file_id" in keys else "",
            drive_status=(row["drive_status"] or "pending") if "drive_status" in keys else "pending",
            sheets_status=(row["sheets_status"] or "pending") if "sheets_status" in keys else "pending",
            sync_error=(row["sync_error"] or "") if "sync_error" in keys else "",
        )
