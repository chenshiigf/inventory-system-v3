"""One-time CLI to import existing product vectors from xinmao_product_vectors_v1.sqlite."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

API_DIR = Path(__file__).resolve().parent.parent
if str(API_DIR) not in sys.path:
    sys.path.insert(0, str(API_DIR))

from app.config import Settings  # noqa: E402
from app.database import create_db_engine, create_session_factory  # noqa: E402
from app.services.ai_vectors import import_legacy_vectors  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser(description="从旧向量索引 SQLite 导入存量商品向量到 v3 缓存库")
    parser.add_argument(
        "--legacy-db",
        required=True,
        help="旧版向量数据库路径，例如 D:/鑫茂数据中心/03_向量索引/xinmao_product_vectors_v1.sqlite",
    )
    parser.add_argument(
        "--data-dir",
        default="",
        help="v3 数据目录（默认读取环境变量 DATA_DIR 或 api/data）",
    )
    args = parser.parse_args()

    base_settings = Settings.from_env()
    settings = (
        Settings(
            data_dir=Path(args.data_dir).expanduser().resolve(),
            ai_embed_model=base_settings.ai_embed_model,
        )
        if args.data_dir.strip()
        else base_settings
    )

    engine = create_db_engine(settings.database_url)
    session_factory = create_session_factory(engine)
    try:
        summary = import_legacy_vectors(
            Path(args.legacy_db),
            session_factory=session_factory,
            uploads_dir=settings.uploads_dir,
            target_vectors_db=settings.ai_vectors_db_path,
            model_name=settings.ai_embed_model,
        )
    finally:
        engine.dispose()

    print("存量向量导入完成：")
    print(f"  v3 主图总数：{summary['total_v3_images']}")
    print(f"  本次导入：{summary['imported']}")
    print(f"  已存在跳过：{summary['already_present']}")
    print(f"  无旧库匹配：{summary['skipped_no_legacy_match']}")
    print(f"  主图文件缺失：{summary['skipped_missing_file']}")
    print(f"  目标向量库：{settings.ai_vectors_db_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
