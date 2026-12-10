"""Daemon that generates LLM summaries of free-text answers.

A process separate from the web application. The two halves communicate only
through the `summaries` table, which serves as a queue:

- the application drops rows with `http_status = 0` into it when a manager
  asks for a survey's summaries to be generated;
- this daemon consumes them one by one and writes the result back.

`http_status` therefore carries both the queue state and the result: `0` is still to
process, `200` is done, any other value is a failure kept for
diagnosis. The daemon never changes `Survey.status`.

The HTTP dialogue with the model is delegated to `oceens.services.llm_client`: this
file knows no URL, no payload format and no particular provider.

To be started by hand only: it loops, writes to the database and contacts an
external service.
"""

import atexit
import json
import logging
import signal
import sys
import time

from dotenv import load_dotenv
from markdown_it import MarkdownIt
from requests.exceptions import RequestException
from sqlmodel import Session, select

from oceens import production_signals
from oceens.core.database import engine
from oceens.models import Answer, LLMProvider, Prompt, Submission, Summary
from oceens.services.llm_client import (
    LLMConfigError,
    ask_model,
    build_cache_session,
    check_model,
    format_error_text,
    format_metadata_text,
)

load_dotenv()

logger = logging.getLogger("uvicorn.error")

# The daemon's name, in its logs (`service.name`) as in Error tracking,
# where it is the identity (`distinct_id`) of everything it sends: it works
# for no signed-in user, and does not invent one.
DAEMON_NAME = "oceens-summaries"


# How long to wait when the queue is empty.
POLL_INTERVAL_SECONDS = 30

REQUEST_TIMEOUT_SECONDS = 120

# Provider used by prompts created before the
# multi-provider configuration (`Prompt.provider_id` NULL).
DEFAULT_PROVIDER_NAME = "Ollama EPF"

# Codes written into `Summary.http_status` for failures that do not come
# from an HTTP response of the provider.
STATUS_MODEL_NOT_FOUND = 404
STATUS_TIMEOUT = 504
STATUS_CONFIG_ERROR = 500


class ProviderError(Exception):
    """Error response from an LLM provider.

    `ask_model()` returns it as a response, without raising: the daemon classifies it
    and stores it in the row. It is an error all the same, reported in this
    form to Error tracking.
    """


def signal_handler(signal_number, frame):
    """Stops the daemon cleanly on Ctrl+C (SIGINT) or SIGTERM.

    `sys.exit` goes through atexit, which sends the last production
    signals. Without a handler, SIGTERM (the one the application sends when it
    stops) would kill the process without sending them.
    """
    logger.info("Arrêt du daemon de synthèses.")
    sys.exit(0)


signal.signal(signal.SIGINT, signal_handler)
signal.signal(signal.SIGTERM, signal_handler)


def get_provider(session, prompt_row):
    """Returns a prompt's provider, or the default provider.

    A NULL `provider_id` corresponds to prompts created before the
    multi-provider configuration: they stay routed to Ollama EPF.
    """
    if prompt_row.provider_id:
        provider = session.get(LLMProvider, prompt_row.provider_id)
        if provider:
            return provider
        logger.warning(
            "Fournisseur %s introuvable, repli sur %s",
            prompt_row.provider_id,
            DEFAULT_PROVIDER_NAME,
        )

    return session.exec(
        select(LLMProvider).where(LLMProvider.name == DEFAULT_PROVIDER_NAME)
    ).first()


def finish_summary(
    session,
    summary_row,
    status,
    summary_text=None,
    metadata_text=None,
    metadata=None,
):
    """Writes a summary's result and takes it out of the queue.

    Every exit from `process_summary()` goes through here: a row whose
    processing fails must still leave state `0`, otherwise the daemon picks it
    up forever and the queue no longer moves.

    `metadata` carries the provider's token counters. They are copied
    into dedicated columns: this is the only chance to capture them, the API does not
    allow asking for them again afterwards.
    """
    summary_row.summary_text = summary_text
    summary_row.metadata_text = metadata_text
    summary_row.http_status = status

    if metadata:
        summary_row.model_used = metadata.get("model")
        summary_row.input_tokens = metadata.get("prompt_count")
        summary_row.output_tokens = metadata.get("eval_count")

    session.add(summary_row)
    session.commit()


def load_verbatims(session, summary_row):
    """Loads the open answers covered by this summary.

    When `module_id` is set, the summary covers a specific
    module/teacher pair (`ME` sections); otherwise it covers the whole
    survey question.
    """
    query = (
        select(Answer.value)
        .join(Submission, Submission.submission_id == Answer.submission_id)
        .where(
            Submission.survey_id == summary_row.survey_id,
            Answer.question_id == summary_row.question_id,
        )
    )

    if summary_row.module_id:
        query = query.where(
            Answer.module_id == summary_row.module_id,
            Answer.teacher == summary_row.teacher,
        )

    # `Answer.value` is nullable: an empty answer would make the join fail.
    return [value for value in session.exec(query).all() if value]


def process_summary(session, summary_row, http_session, md, checked_models, signals):
    """Processes one queue row. Always returns after taking it out of state 0.

    Every failure caught from the provider is also sent to Error
    tracking through `signals.report()`: once caught, it would not get there on its own.
    """

    prompt_row = session.get(Prompt, summary_row.prompt_id)
    if not prompt_row:
        logger.warning(
            "Synthèse %s : prompt %s introuvable",
            summary_row.summary_id,
            summary_row.prompt_id,
        )
        finish_summary(
            session,
            summary_row,
            STATUS_CONFIG_ERROR,
            metadata_text="Prompt introuvable.",
        )
        return

    provider = get_provider(session, prompt_row)
    if not provider:
        logger.error("Aucun fournisseur LLM configuré (ni prompt, ni défaut).")
        finish_summary(
            session,
            summary_row,
            STATUS_CONFIG_ERROR,
            metadata_text="Aucun fournisseur LLM configuré.",
        )
        return

    model = prompt_row.model or provider.default_model

    # Model check, cached per (provider, model): a
    # provider that is down must not make the rows that target another
    # provider fail.
    cache_key = (provider.provider_id, model)
    if cache_key not in checked_models:
        try:
            checked_models[cache_key] = check_model(
                provider, model, session=http_session
            )
        except (LLMConfigError, RequestException) as error:
            # Not remembered: the outage may be transient.
            logger.exception(
                "Vérification du modèle %s impossible chez %s", model, provider.name
            )
            signals.report(error)
            finish_summary(
                session, summary_row, STATUS_CONFIG_ERROR, metadata_text=str(error)
            )
            return

    if not checked_models[cache_key]:
        # Historically the daemon stopped here (`exit(1)`). A single
        # misconfigured prompt then blocked the whole queue.
        logger.warning(
            "Modèle %s indisponible chez %s : synthèse %s marquée en échec",
            model,
            provider.name,
            summary_row.summary_id,
        )
        finish_summary(
            session,
            summary_row,
            STATUS_MODEL_NOT_FOUND,
            metadata_text=f"Modèle {model} indisponible chez {provider.name}.",
        )
        return

    verbatims = load_verbatims(session, summary_row)
    if not verbatims:
        logger.warning("Synthèse %s : aucun verbatim", summary_row.summary_id)
        finish_summary(
            session,
            summary_row,
            STATUS_CONFIG_ERROR,
            metadata_text="Aucun verbatim à synthétiser.",
        )
        return

    # `{ANSWERS}` is part of the contract: every prompt in the database uses it.
    full_prompt = prompt_row.prompt_text.replace("{ANSWERS}", "|".join(verbatims))

    logger.info(
        "Synthèse %s : %d verbatims, modèle %s via %s",
        summary_row.summary_id,
        len(verbatims),
        model,
        provider.name,
    )

    try:
        answer, metadata, status_code = ask_model(
            provider,
            model,
            full_prompt,
            session=http_session,
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
    except LLMConfigError as error:
        logger.error("Fournisseur %s mal configuré : %s", provider.name, error)
        signals.report(error)
        finish_summary(
            session, summary_row, STATUS_CONFIG_ERROR, metadata_text=str(error)
        )
        return
    except RequestException as error:
        logger.warning("Appel au fournisseur %s en échec : %s", provider.name, error)
        signals.report(error)
        finish_summary(
            session, summary_row, STATUS_TIMEOUT, metadata_text=str(error)
        )
        return

    if not answer:
        # The provider's raw JSON goes to the logs, for diagnosis;
        # the database gets the readable version, which says what to fix (exhausted
        # credit, rate exceeded, key refused…).
        error_text = format_error_text(provider, model, status_code, metadata)
        logger.warning(
            "Synthèse %s : réponse vide (HTTP %s) — %s — réponse brute : %s",
            summary_row.summary_id,
            status_code,
            error_text,
            json.dumps(metadata, default=str),
        )
        signals.report(ProviderError(error_text))
        finish_summary(
            session,
            summary_row,
            status_code,
            metadata_text=error_text,
        )
        return

    metadata_text = format_metadata_text(metadata)
    logger.info("Synthèse %s : %s", summary_row.summary_id, metadata_text)

    finish_summary(
        session,
        summary_row,
        status_code,
        summary_text=md.render(answer),
        metadata_text=metadata_text,
        metadata=metadata,
    )


def work_on_summary(session, summary_row, http_session, md, checked_models, signals):
    """Processes one queue row, whatever happens while processing it."""
    try:
        # What the daemon reports during this job carries the survey: its
        # errors are counted in surveys reached. An unexpected exception
        # leaves this context captured, before the safety net.
        with signals.work_context(survey_id=summary_row.survey_id):
            process_summary(
                session, summary_row, http_session, md, checked_models, signals
            )
    except Exception:
        # Safety net: an unexpected exception must neither stop the
        # daemon nor leave the row stuck at 0.
        logger.exception(
            "Erreur inattendue sur la synthèse %s", summary_row.summary_id
        )
        session.rollback()
        finish_summary(
            session,
            summary_row,
            STATUS_CONFIG_ERROR,
            metadata_text="Erreur interne pendant la génération.",
        )


def main():
    """Daemon entry point: wires the production signals, then `run()`."""
    logging.basicConfig(
        level=logging.INFO,
        format="%(levelname)s:     %(message)s",
    )
    # After basicConfig, as in the application after uvicorn's
    # configuration: the log handler is added to the process's one. Shutdown
    # goes through atexit and not a `finally`: the sends go out after
    # `main()` exits, once the exception that kills the daemon is captured.
    signals = production_signals.start(DAEMON_NAME)
    atexit.register(signals.shutdown)
    # An exception that kills the daemon leaves this context captured under its
    # name; `sys.excepthook` knows it is already captured and does not send it a
    # second time, under a random identity.
    with signals.process_context(DAEMON_NAME):
        run(signals)


def run(signals):
    """Main loop of the daemon: unstacks the `summaries` queue continuously.

    As long as there is a row with http_status=0, it is processed; otherwise we wait
    POLL_INTERVAL_SECONDS before checking again. Any unexpected exception is
    caught so as never to stop the daemon nor block a row.
    """
    md = MarkdownIt()  # markdown → HTML converter for the final rendering
    http_session = build_cache_session("cache_llm.db")

    # Model availability, remembered per (provider, model) for the
    # lifetime of the process.
    checked_models = {}

    logger.info("Daemon de synthèses démarré.")

    while True:
        with Session(engine) as session:
            summary_row = session.exec(
                select(Summary).where(Summary.http_status == 0)
            ).first()

            if not summary_row:
                time.sleep(POLL_INTERVAL_SECONDS)
                continue

            work_on_summary(
                session, summary_row, http_session, md, checked_models, signals
            )


if __name__ == "__main__":
    main()
