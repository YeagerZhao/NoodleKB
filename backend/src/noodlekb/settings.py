"""Read explicit process settings without opening a user's configuration files."""

import os
from dataclasses import dataclass, field
from pathlib import Path


@dataclass(frozen=True)
class Settings:
    # repr=False 避免调试时无意打印数据库密码和本人凭证。
    database_url: str = field(repr=False)
    knowledge_root: Path
    data_root: Path
    owner_key: str = field(repr=False)
    mineru_api_token: str = field(default="", repr=False)
    embedding_api_key: str = field(default="", repr=False)
    embedding_base_url: str = field(default="", repr=False)
    embedding_model: str = "text-embedding-v4"
    embedding_provider_id: str = "dashscope"
    embedding_dimensions: int = 1024
    embedding_allow_query_cloud: bool = False
    chunk_mode: str = "v2"
    tokenizer_path: Path | None = field(default=None, repr=False)
    tokenizer_sha256: str = ""
    default_search_mode: str = "lexical"

    def __post_init__(self) -> None:
        if self.chunk_mode not in {"v2", "structured-token-v1"} or self.default_search_mode not in {"lexical", "vector", "hybrid"}:
            raise ValueError("Unknown retrieval configuration")
        if type(self.embedding_dimensions) is not int or self.embedding_dimensions != 1024:
            raise ValueError("This release uses 1024-dimensional embeddings")
        if bool(self.embedding_api_key) != bool(self.embedding_base_url):
            raise ValueError("Embedding key and endpoint must be configured together")
        if not self.database_url.startswith("postgresql+psycopg://"):
            raise ValueError("NOODLE_DATABASE_URL 必须使用 postgresql+psycopg 连接。")
        if len(self.owner_key) < 32:
            raise ValueError("NOODLE_OWNER_KEY 至少需要32个字符。")
        object.__setattr__(self, "knowledge_root", Path(self.knowledge_root).expanduser().resolve())
        object.__setattr__(self, "data_root", Path(self.data_root).expanduser().resolve())
        if not self.knowledge_root.is_dir():
            raise ValueError("NOODLE_KNOWLEDGE_ROOT 必须指向已存在的资料目录。")
        if self.knowledge_root == self.data_root:
            raise ValueError("资料目录与内部数据目录不能相同。")

    @classmethod
    def from_env(cls) -> "Settings":
        def required(name: str) -> str:
            value = os.environ.get(name)
            if not value or not value.strip():
                raise ValueError(f"需要设置 {name}。")
            return value

        # .env 是否加载由启动命令决定；本模块只读取进程环境。
        return cls(
            database_url=required("NOODLE_DATABASE_URL"),
            knowledge_root=Path(required("NOODLE_KNOWLEDGE_ROOT")),
            data_root=Path(required("NOODLE_DATA_DIR")),
            owner_key=required("NOODLE_OWNER_KEY"),
            mineru_api_token=os.environ.get("MINERU_API_TOKEN", "").strip(),
            embedding_api_key=os.environ.get("EMBEDDING_API_KEY", "").strip(),
            embedding_base_url=os.environ.get("EMBEDDING_BASE_URL", "").strip(),
            embedding_model=os.environ.get("EMBEDDING_MODEL", "text-embedding-v4").strip(),
            embedding_provider_id=os.environ.get("EMBEDDING_PROVIDER_ID", "dashscope").strip(),
            embedding_dimensions=int(os.environ.get("EMBEDDING_DIMENSIONS", "1024")),
            embedding_allow_query_cloud=os.environ.get("NOODLE_EMBEDDING_ALLOW_QUERY_CLOUD", "false").casefold() == "true",
            chunk_mode=os.environ.get("NOODLE_CHUNK_MODE", "v2"),
            tokenizer_path=Path(os.environ["NOODLE_TOKENIZER_PATH"]) if os.environ.get("NOODLE_TOKENIZER_PATH") else None,
            tokenizer_sha256=os.environ.get("NOODLE_TOKENIZER_SHA256", ""),
            default_search_mode=os.environ.get("NOODLE_DEFAULT_SEARCH_MODE", "lexical"),
        )
