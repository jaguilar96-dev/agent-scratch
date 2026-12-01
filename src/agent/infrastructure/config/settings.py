
from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


ROOT = Path(__file__).resolve().parents[4]
ENV_FILE = ROOT / ".env"


class AuthProvider(StrEnum):
    API_KEY = "api_key"
    ENTRA_ID = "entra_id"


class KnowledgeBaseKind(StrEnum):
    LOCAL = "local"
    AZURE_SEARCH = "azure_search"


class JudgeKind(StrEnum):
    LOCAL = "local"
    AZURE_EVALUATION = "azure_evaluation"


class _EnvSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        extra="ignore",
    )


class FoundrySettings(_EnvSettings):
    model_config = SettingsConfigDict(env_prefix="FOUNDRY_")

    endpoint: str = ""
    auth_provider: AuthProvider = AuthProvider.ENTRA_ID
    api_key: SecretStr = SecretStr("")
    deployment: str = "gpt-5-mini"
    embedding_deployment: str = "text-embedding-3-small"
    judge_deployment: str = "gpt-5-mini"
    decision_deployment: str = "decision-1"
    timeout_s: float = Field(30, gt=0)
    max_retries: int = Field(2, ge=0)


class IngestSettings(_EnvSettings):
    model_config = SettingsConfigDict(env_prefix="INGEST_")

    corpus_dir: Path = ROOT / "data" / "corpus"
    data_dir: Path = ROOT / "data"
    chunk_max_chars: int = Field(1500, ge=200)
    batch_size: int = Field(16, ge=1)


class SearchSettings(_EnvSettings):
    model_config = SettingsConfigDict(env_prefix="SEARCH_")

    endpoint: str = ""
    index: str = ""
    top_k: int = Field(5, ge=1, le=20)


class Settings(_EnvSettings):
    domain: str = "fraud"
    max_turns: int = Field(10, ge=1)
    knowledge_base: KnowledgeBaseKind = KnowledgeBaseKind.LOCAL
    judge: JudgeKind = JudgeKind.LOCAL

    foundry: FoundrySettings = Field(
        default_factory=FoundrySettings
    )
    ingest: IngestSettings = Field(
        default_factory=IngestSettings
    )
    search: SearchSettings = Field(
        default_factory=SearchSettings
    )
