"""Production signals: the service's errors and logs, sent to PostHog.

Three settings, read from the environment of each deployed environment:

- `POSTHOG_PROJECT_TOKEN`: the PostHog project token (`phc_…`);
- `POSTHOG_HOST`: the ingestion host, `https://eu.i.posthog.com`;
- `POSTHOG_ENVIRONMENT`: `staging` or `production`.

All three, or none. Without the token (development machine, fresh clone), nothing
is wired: the service starts and answers exactly as before. With the
token but without the host or the environment, the service refuses to start
(`ValueError: POSTHOG_ENVIRONMENT missing`): otherwise a staging's errors
would mix silently with production's. No value is committed.

`start()` is called at the startup of each process of the service (the application's
`lifespan`, the daemon's `main()`), never at import: uvicorn applies
its own logging configuration after import, and would remove the handler
set here. `shutdown()` flushes the queues at shutdown, so that a redeploy does not
lose the last sends.
"""

from contextlib import contextmanager, nullcontext
import logging
import os

import posthog
from opentelemetry.exporter.otlp.proto.http._log_exporter import OTLPLogExporter
from opentelemetry.sdk._logs import LoggerProvider, LoggingHandler
from opentelemetry.sdk._logs.export import BatchLogRecordProcessor
from opentelemetry.sdk.resources import Resource

from oceens.core.auth import get_current_user

# OTLP path of PostHog Logs, appended to POSTHOG_HOST.
LOGS_PATH = "/i/v1/logs"

# The loggers OcéENS's code uses. Under uvicorn, `uvicorn` does not propagate
# to the root (and `uvicorn.error` propagates to it only): a handler
# set on the root would never see them.
SERVICE_LOGGERS = ("uvicorn", "uvicorn.error")


class ProductionSignals:
    """What `start()` wired, and what to unwire it with.

    Off (`client` is None) when a setting is missing: the contexts, `report()`
    and `shutdown()` then do nothing.
    """

    def __init__(self, client=None, logger_provider=None, handler=None, loggers=()):
        self._client = client
        self._logger_provider = logger_provider
        self._handler = handler
        self._loggers = loggers

    def request_context(self, request):
        """PostHog context of a request, identified by the signed-in user.

        An exception that leaves it is captured with that identity, then
        re-raised as is: the response does not change. To be opened
        inside `SessionMiddleware`, which loads the session.
        """
        if self._client is None:
            return nullcontext()
        return self._identified_context(request)

    @contextmanager
    def _identified_context(self, request):
        # Without the client, the context would capture through PostHog's global
        # client, never initialised: no exception would arrive.
        with posthog.new_context(client=self._client):
            # With no signed-in user, no identity: we do not invent one.
            email = (get_current_user(request) or {}).get("email")
            if email:
                posthog.identify_context(email)
            yield

    def process_context(self, distinct_id):
        """PostHog context of a process with no user, under a fixed name.

        Outside a request, nobody is signed in: with no identity, the SDK would give
        each event a random id, and one error would count as many
        users as occurrences. So the process signs everything it
        sends with its own name. An exception that leaves the context is
        captured under that name, then re-raised: `sys.excepthook` then recognises it
        as already captured, and does not send it a second time without
        identity.
        """
        if self._client is None:
            return nullcontext()
        return self._named_context(distinct_id)

    @contextmanager
    def _named_context(self, distinct_id):
        with posthog.new_context(client=self._client):
            posthog.identify_context(distinct_id)
            yield

    def work_context(self, **properties):
        """PostHog context of a job, its `properties` on everything sent inside it.

        To be opened inside `process_context()`, whose identity it keeps.
        """
        if self._client is None:
            return nullcontext()
        return self._tagged_context(properties)

    @contextmanager
    def _tagged_context(self, properties):
        with posthog.new_context(client=self._client):
            for name, value in properties.items():
                posthog.tag(name, value)
            yield

    def report(self, exception):
        """Sends Error tracking an exception the code caught.

        Once caught, it leaves no context: nothing would capture it. It
        is sent with the identity and properties of the open context.
        """
        if self._client is None:
            return
        self._client.capture_exception(exception)

    def shutdown(self):
        """Flushes the send queues and unwires the log handler."""
        if self._client is None:
            return
        for logger in self._loggers:
            logger.removeHandler(self._handler)
        self._logger_provider.shutdown()
        self._client.shutdown()


def read_settings():
    """The three settings `(token, host, environment)`, or None without a token.

    Raises `ValueError`, naming the setting, if the token is set without the host
    or without the environment.
    """
    token = os.environ.get("POSTHOG_PROJECT_TOKEN", "").strip()
    if not token:
        return None
    host = os.environ.get("POSTHOG_HOST", "").strip().rstrip("/")
    if not host:
        raise ValueError("POSTHOG_HOST missing")
    environment = os.environ.get("POSTHOG_ENVIRONMENT", "").strip()
    if not environment:
        raise ValueError("POSTHOG_ENVIRONMENT missing")
    return token, host, environment


def start(service_name):
    """Wires errors and logs to PostHog, if all three settings are set.

    Raises `ValueError` on a partial setting, like `read_settings()`.
    """
    settings = read_settings()
    if settings is None:
        return ProductionSignals()
    token, host, environment = settings

    client = posthog.Posthog(
        token,
        host=host,
        enable_exception_autocapture=True,
        super_properties={"environment": environment},
    )

    logger_provider = LoggerProvider(
        resource=Resource.create(
            {"service.name": service_name, "deployment.environment": environment}
        )
    )
    logger_provider.add_log_record_processor(
        BatchLogRecordProcessor(
            OTLPLogExporter(
                endpoint=host + LOGS_PATH,
                headers={"Authorization": f"Bearer {token}"},
            )
        )
    )
    handler = LoggingHandler(logger_provider=logger_provider)

    # The root, plus each logger of the service that does not propagate. Never a
    # logger that propagates: its line would be sent twice.
    loggers = [logging.getLogger()] + [
        logger
        for logger in map(logging.getLogger, SERVICE_LOGGERS)
        if not logger.propagate
    ]
    for logger in loggers:
        logger.addHandler(handler)

    return ProductionSignals(client, logger_provider, handler, loggers)
