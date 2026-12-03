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

    def __post_init__(self) -> None:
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
        )
