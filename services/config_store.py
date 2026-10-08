"""Runtime configuration: search queries and candidate profile.

Source order (first hit wins):  env var (queries only) -> local file path -> Blob Storage.

Blob Storage is the default for production: edit ``config/profile.json`` or
``config/search_queries.json`` in the storage account (portal, Storage Explorer, or
``az storage blob upload``) and the change is live within ``CONFIG_CACHE_TTL_SECONDS``
- no redeploy. Invalid edits raise ``ConfigError`` and the *previous good* value keeps
being used, so a typo cannot silently stop the pipeline.
"""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any, Callable

from core.config import Settings
from core.errors import ConfigError
from core.logging import StageLogger
from models.candidate_profile import CandidateProfile
from models.search_config import SearchQuery, parse_search_queries

log = StageLogger("config")


class ConfigStore:
    def __init__(self, settings: Settings, *, blob_reader: Callable[[str, str], str | None] | None = None,
                 clock: Callable[[], float] = time.monotonic):
        self._s = settings
        self._blob_reader = blob_reader or self._default_blob_reader
        self._clock = clock
        self._cache: dict[str, tuple[float, Any]] = {}

    # ---- sources ---------------------------------------------------------------------
    def _default_blob_reader(self, container: str, blob: str) -> str | None:
        from azure.core.exceptions import ResourceNotFoundError
        from azure.storage.blob import BlobServiceClient

        s = self._s
        if s.storage_connection_string:
            svc = BlobServiceClient.from_connection_string(s.storage_connection_string)
        elif s.storage_account_name:
            from azure.identity import DefaultAzureCredential

            svc = BlobServiceClient(f"https://{s.storage_account_name}.blob.core.windows.net",
                                    credential=DefaultAzureCredential())
        else:
            return None
        try:
            return svc.get_blob_client(container, blob).download_blob().readall().decode("utf-8")
        except ResourceNotFoundError:
            return None

    def _read_raw(self, *, path: str, container: str, blob: str) -> str:
        if path:
            p = Path(path)
            if not p.is_absolute():
                p = Path(__file__).resolve().parent.parent / p
            if p.exists():
                return p.read_text(encoding="utf-8")
            raise ConfigError(f"config file not found: {p}")
        raw = self._blob_reader(container, blob)
        if raw is None:
            raise ConfigError(f"config blob not found: {container}/{blob} (and no local path configured)")
        return raw

    def _cached(self, key: str, loader: Callable[[], Any]) -> Any:
        now = self._clock()
        hit = self._cache.get(key)
        if hit and now - hit[0] < self._s.config_cache_ttl_seconds:
            return hit[1]
        try:
            value = loader()
        except Exception as exc:
            if hit:  # keep serving last known-good config
                log.warning("config.reload_failed_using_cached", key=key, error=str(exc))
                self._cache[key] = (now, hit[1])
                return hit[1]
            raise
        self._cache[key] = (now, value)
        return value

    # ---- public ------------------------------------------------------------------------
    def search_queries(self) -> list[SearchQuery]:
        def load() -> list[SearchQuery]:
            if self._s.job_search_queries_env.strip():
                return parse_search_queries(self._s.job_search_queries_env)
            raw = self._read_raw(path=self._s.search_queries_path, container=self._s.config_blob_container,
                                 blob=self._s.search_queries_blob)
            return parse_search_queries(raw)

        queries = self._cached("queries", load)
        if not queries:
            raise ConfigError("no enabled search queries configured")
        return queries

    def profile(self) -> CandidateProfile:
        def load() -> CandidateProfile:
            raw = self._read_raw(path=self._s.profile_path, container=self._s.config_blob_container,
                                 blob=self._s.profile_blob)
            try:
                return CandidateProfile.model_validate(json.loads(raw))
            except Exception as exc:
                raise ConfigError(f"candidate profile is invalid: {exc}") from exc

        return self._cached("profile", load)
