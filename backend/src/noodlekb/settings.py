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
    answer_api_key: str = field(default="", repr=False)
    answer_base_url: str = field(default="", repr=False)
    answer_model: str = ""
    answer_provider_id: str = "openai-compatible"
    answer_input_token_limit: int = 16000
    answer_max_output_tokens: int = 1200
    answer_timeout_seconds: float = 45.0
    answer_allow_generation_cloud: bool = False
    note_generation_input_token_limit: int = 262144
    note_generation_max_output_tokens: int = 8000
    note_generation_timeout_seconds: float = 120.0
    vision_api_key: str = field(default="", repr=False)
    vision_base_url: str = field(default="", repr=False)
    vision_model: str = ""
    vision_provider_id: str = "doubao"
    vision_input_token_limit: int = 16384
    vision_max_output_tokens: int = 4000
    vision_timeout_seconds: float = 90.0
    vision_allow_cloud: bool = False
    rerank_api_key: str = field(default="", repr=False)
    rerank_endpoint: str = field(default="", repr=False)
    rerank_model: str = "qwen3-rerank"
    rerank_allow_cloud: bool = False
    translation_api_key: str = field(default="", repr=False)
    translation_base_url: str = field(default="", repr=False)
    translation_model: str = ""
    translation_provider_id: str = "openai-compatible"
    translation_allow_cloud: bool = False
    mcp_client_profiles: object = field(default_factory=dict, repr=False)
    mcp_host_vision_clients: frozenset[str] = field(default_factory=frozenset, repr=False)
    mcp_host_candidate_clients: frozenset[str] = field(default_factory=frozenset, repr=False)
    mcp_host_publish_clients: frozenset[str] = field(default_factory=frozenset, repr=False)
    mcp_file_projects: object = field(default_factory=dict, repr=False)
    fast_min_score: float | None = None
    enhanced_min_score: float | None = None
    vision_concurrency: int = 2
    vision_page_fragment_guidance: bool = True
    generation_delivery_policy: str | None = None
    note_generation_review_max_output_tokens: int | None = None
    note_generation_draft_max_output_tokens: int | None = None
    answer_reasoning_max_output_tokens: int | None = None

    def __post_init__(self) -> None:
        if type(self.vision_concurrency) is not int or not 1 <= self.vision_concurrency <= 4:
            raise ValueError("NOODLE_VISION_CONCURRENCY must be between 1 and 4")
        if self.generation_delivery_policy not in {None, "graceful-closeout-v1"}:
            raise ValueError("NOODLE_GENERATION_DELIVERY_POLICY must be empty or 'graceful-closeout-v1'")
        from .evidence_selection import parse_threshold
        object.__setattr__(self, "fast_min_score", parse_threshold(self.fast_min_score, "NOODLE_FAST_MIN_SCORE"))
        object.__setattr__(self, "enhanced_min_score", parse_threshold(self.enhanced_min_score, "NOODLE_ENHANCED_MIN_SCORE"))
        from .mcp_policy import parse_profiles, parse_file_projects
        object.__setattr__(self, "mcp_file_projects", parse_file_projects(self.mcp_file_projects))
        object.__setattr__(self, "mcp_client_profiles", parse_profiles(self.mcp_client_profiles))
        import re
        if (not isinstance(self.mcp_host_vision_clients, frozenset)
                or any(not isinstance(x,str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}",x)
                       for x in self.mcp_host_vision_clients)):
            raise ValueError("Invalid MCP host vision allow-list")
        if (not isinstance(self.mcp_host_candidate_clients,frozenset)
                or not self.mcp_host_candidate_clients <= self.mcp_host_vision_clients):
            raise ValueError("Host candidate clients also require host vision opt-in")
        if (not isinstance(self.mcp_host_publish_clients,frozenset)
                or not self.mcp_host_publish_clients <= self.mcp_host_candidate_clients):
            raise ValueError("Host publish clients require separate candidate opt-in")
        if bool(self.vision_api_key) != bool(self.vision_base_url):
            raise ValueError("Vision key and endpoint must be configured together")
        if self.vision_api_key:
            from .generation_vision_client import VisionConfig
            VisionConfig(self.vision_api_key, self.vision_base_url, self.vision_model,
                provider_id=self.vision_provider_id, input_token_limit=self.vision_input_token_limit,
                max_output_tokens=self.vision_max_output_tokens, timeout_seconds=self.vision_timeout_seconds,
                page_fragment_guidance=self.vision_page_fragment_guidance)
        if bool(self.translation_api_key) != bool(self.translation_base_url):
            raise ValueError("Translation key and endpoint must be configured together")
        if self.translation_api_key:
            from .query_translation import TranslationConfig
            TranslationConfig(self.translation_api_key, self.translation_base_url, self.translation_model,
                              provider_id=self.translation_provider_id)
        if bool(self.rerank_api_key) != bool(self.rerank_endpoint):
            raise ValueError("Rerank key and endpoint must be configured together")
        if self.rerank_api_key:
            from .reranking import RerankConfig
            RerankConfig(self.rerank_api_key, self.rerank_endpoint, self.rerank_model)
        if bool(self.answer_api_key) != bool(self.answer_base_url):
            raise ValueError("Answer key and endpoint must be configured together")
        if self.answer_api_key:
            from .answers import AnswerConfig
            AnswerConfig(self.answer_api_key, self.answer_base_url, model=self.answer_model,
                         provider_id=self.answer_provider_id, input_token_limit=self.note_generation_input_token_limit,
                         max_output_tokens=self.note_generation_max_output_tokens,
                         draft_max_output_tokens=self.note_generation_draft_max_output_tokens,
                         review_max_output_tokens=self.note_generation_review_max_output_tokens,
                         timeout_seconds=self.note_generation_timeout_seconds)
            AnswerConfig(self.answer_api_key, self.answer_base_url, model=self.answer_model,
                         provider_id=self.answer_provider_id, input_token_limit=self.answer_input_token_limit,
                         review_max_output_tokens=self.answer_reasoning_max_output_tokens,
                         max_output_tokens=self.answer_max_output_tokens, timeout_seconds=self.answer_timeout_seconds)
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

        note_window = int(os.environ.get("NOTE_GENERATION_INPUT_TOKEN_LIMIT", "262144"))
        note_output = int(os.environ.get("NOTE_GENERATION_MAX_OUTPUT_TOKENS", "8000"))
        draft_output = os.environ.get("NOTE_GENERATION_DRAFT_MAX_OUTPUT_TOKENS")
        review_output = os.environ.get("NOTE_GENERATION_REVIEW_MAX_OUTPUT_TOKENS")
        # Thinking and the verdict share the same completion allowance.
        review_limit = int(review_output) if review_output is not None else (
            16000 if note_output < 16000 < note_window else None)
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
            answer_api_key=os.environ.get("ANSWER_API_KEY", "").strip(),
            answer_base_url=os.environ.get("ANSWER_BASE_URL", "").strip(),
            answer_model=os.environ.get("ANSWER_MODEL", "").strip(),
            answer_provider_id=os.environ.get("ANSWER_PROVIDER_ID", "openai-compatible").strip(),
            answer_input_token_limit=int(os.environ.get("ANSWER_INPUT_TOKEN_LIMIT", "16000")),
            answer_max_output_tokens=int(os.environ.get("ANSWER_MAX_OUTPUT_TOKENS", "1200")),
            answer_reasoning_max_output_tokens=(
                int(value) if (value := os.environ.get("ANSWER_REASONING_MAX_OUTPUT_TOKENS")) else None),
            answer_timeout_seconds=float(os.environ.get("ANSWER_TIMEOUT_SECONDS", "45")),
            answer_allow_generation_cloud=os.environ.get("NOODLE_ANSWER_ALLOW_GENERATION_CLOUD", "false").casefold() == "true",
            note_generation_input_token_limit=note_window,
            note_generation_max_output_tokens=note_output,
            note_generation_draft_max_output_tokens=int(draft_output) if draft_output is not None else None,
            note_generation_review_max_output_tokens=review_limit,
            note_generation_timeout_seconds=float(os.environ.get("NOTE_GENERATION_TIMEOUT_SECONDS", "120")),
            vision_api_key=os.environ.get("VISION_API_KEY", "").strip(),
            vision_base_url=os.environ.get("VISION_BASE_URL", "").strip(),
            vision_model=os.environ.get("VISION_MODEL", "").strip(),
            vision_provider_id=os.environ.get("VISION_PROVIDER_ID", "doubao").strip(),
            vision_input_token_limit=int(os.environ.get("VISION_INPUT_TOKEN_LIMIT", "16384")),
            vision_max_output_tokens=int(os.environ.get("VISION_MAX_OUTPUT_TOKENS", "4000")),
            vision_timeout_seconds=float(os.environ.get("VISION_TIMEOUT_SECONDS", "90")),
            vision_allow_cloud=os.environ.get("NOODLE_VISION_ALLOW_CLOUD", "false").casefold() == "true",
            vision_concurrency=int(os.environ.get("NOODLE_VISION_CONCURRENCY", "2")),
            vision_page_fragment_guidance=os.environ.get("NOODLE_VISION_PAGE_FRAGMENT_GUIDANCE", "true").casefold() == "true",
            generation_delivery_policy=os.environ.get("NOODLE_GENERATION_DELIVERY_POLICY", "graceful-closeout-v1").strip() or None,
            rerank_api_key=os.environ.get("RERANK_API_KEY", "").strip(),
            rerank_endpoint=os.environ.get("RERANK_ENDPOINT", "").strip(),
            rerank_model=os.environ.get("RERANK_MODEL", "qwen3-rerank").strip(),
            rerank_allow_cloud=os.environ.get("NOODLE_RERANK_ALLOW_CLOUD", "false").casefold() == "true",
            translation_api_key=os.environ.get("QUERY_TRANSLATION_API_KEY", "").strip(),
            translation_base_url=os.environ.get("QUERY_TRANSLATION_BASE_URL", "").strip(),
            translation_model=os.environ.get("QUERY_TRANSLATION_MODEL", "").strip(),
            translation_provider_id=os.environ.get("QUERY_TRANSLATION_PROVIDER_ID", "openai-compatible").strip(),
            translation_allow_cloud=os.environ.get("NOODLE_QUERY_TRANSLATION_ALLOW_CLOUD", "false").casefold() == "true",
            mcp_client_profiles=os.environ.get("NOODLE_MCP_CLIENT_PROFILES", "{}"),
            mcp_file_projects=os.environ.get("NOODLE_MCP_FILE_PROJECTS", "{}"),
            mcp_host_vision_clients=frozenset(x.strip() for x in os.environ.get(
                "NOODLE_MCP_HOST_VISION_CLIENTS", "").split(",") if x.strip()),
            mcp_host_candidate_clients=frozenset(x.strip() for x in os.environ.get(
                "NOODLE_MCP_HOST_CANDIDATE_CLIENTS","").split(",") if x.strip()),
            mcp_host_publish_clients=frozenset(x.strip() for x in os.environ.get(
                "NOODLE_MCP_HOST_PUBLISH_CLIENTS","").split(",") if x.strip()),
            fast_min_score=os.environ.get("NOODLE_FAST_MIN_SCORE", ""),
            enhanced_min_score=os.environ.get("NOODLE_ENHANCED_MIN_SCORE", ""),
        )
