"""In-memory stand-ins for external services (Brave, Firecrawl, Gemini, queues, notifier)."""

from core.errors import PermanentError, TransientError
from models.evaluation import LLMEvaluation
from models.job import SearchHit
from services.firecrawl import ScrapeResult
from services.gemini import EvaluationOutcome

JOB_TEXT = "# Backend Engineer at Example Corp\n" + "You will build services in Python. " * 20


class FakeBrave:
    def __init__(self, by_query):
        self.by_query, self.calls = by_query, []

    def search(self, q):
        self.calls.append(q.query)
        r = self.by_query[q.query]
        if isinstance(r, Exception):
            raise r
        return [SearchHit(url=u, title=t, domain=u.split("/")[2]) for u, t in r]


class FakeConfig:
    def __init__(self, queries, profile):
        self._q, self._p = queries, profile

    def search_queries(self):
        return self._q

    def profile(self):
        return self._p


class FakeQueue:
    def __init__(self, fail=False):
        self.sent, self.fail = [], fail

    def _send(self, m):
        if self.fail:
            raise TransientError("queue down")
        self.sent.append(m)

    send_discovered = send_notification = publish = _send


class FakeFirecrawl:
    def __init__(self, text=JOB_TEXT, error=None):
        self.text, self.error, self.calls = text, error, 0

    def scrape(self, url, job_id=None):
        self.calls += 1
        if self.error:
            raise self.error
        return ScrapeResult(url=url, final_url=url, title="Backend Engineer", markdown=self.text, status_code=200,
                            metadata={"statusCode": 200}, attempts=1)


class FakeEvaluator:
    prompt_version = "1.0.0"

    def __init__(self, eval_dict, error=None):
        self.eval_dict, self.error, self.calls = eval_dict, error, 0

    def evaluate(self, **kw):
        self.calls += 1
        if self.error:
            raise self.error
        return EvaluationOutcome(LLMEvaluation.model_validate(self.eval_dict), 1, "1.0.0", "gemini-3.6-flash", False)


class FakeNotifier:
    name = "fake"

    def __init__(self, error=None):
        self.sent, self.error = [], error

    def send(self, note):
        if self.error:
            raise self.error
        self.sent.append(note)
        return f"id{len(self.sent)}"
