"""Lazy dependency container.

Each Azure function asks only for what it needs, so e.g. the scraper never requires
``GEMINI_API_KEY`` and a missing optional setting does not break unrelated stages.
Instances are cached per worker process (connection pools, HTTP clients are reused
across invocations - the recommended pattern for Azure Functions).
"""

from __future__ import annotations

from functools import cached_property

from core.config import Settings, get_settings
from services.brave_search import BraveSearchClient
from services.budget import BudgetGuard
from services.config_store import ConfigStore
from services.database import Database
from services.firecrawl import FirecrawlClient
from services.gemini import GeminiClient, JobEvaluator, PromptTemplate
from services.notifications import build_notifier
from services.queues import ScrapedJobPublisher, StorageQueueSender


class Container:
    def __init__(self, settings: Settings | None = None):
        self.settings = settings or get_settings()

    @cached_property
    def db(self) -> Database:
        return Database(self.settings)

    @cached_property
    def config(self) -> ConfigStore:
        return ConfigStore(self.settings)

    @cached_property
    def firecrawl_budget(self) -> BudgetGuard:
        return BudgetGuard(self.db, "firecrawl", self.settings.firecrawl_limits)

    @cached_property
    def brave_budget(self) -> BudgetGuard:
        return BudgetGuard(self.db, "brave", self.settings.brave_limits)

    @cached_property
    def brave(self) -> BraveSearchClient:
        return BraveSearchClient(self.settings, budget=self.brave_budget)

    @cached_property
    def ingest_queue(self) -> StorageQueueSender:
        return StorageQueueSender(self.settings, self.settings.ingest_queue_name)

    @cached_property
    def notification_queue(self) -> StorageQueueSender:
        return StorageQueueSender(self.settings, self.settings.notification_queue_name)

    @cached_property
    def firecrawl(self) -> FirecrawlClient:
        return FirecrawlClient(self.settings, budget=self.firecrawl_budget)

    @cached_property
    def publisher(self) -> ScrapedJobPublisher:
        return ScrapedJobPublisher(self.settings)

    @cached_property
    def evaluator(self) -> JobEvaluator:
        s = self.settings
        return JobEvaluator(s, GeminiClient(s), PromptTemplate.load(s.prompt_path))

    @cached_property
    def notifier(self):
        return build_notifier(self.settings)


_container: Container | None = None


def get_container() -> Container:
    global _container
    if _container is None:
        _container = Container()
    return _container
