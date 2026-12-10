"""CSV export of a survey's answers.

Flattens a complete survey into a table (one row per answer), applies a
stable business sort and returns a downloadable HTTP response. The
utf-8-sig encoding makes sure accents open correctly in Excel.
"""

import re

import pandas as pd
from fastapi.responses import Response


# Columns of the exported CSV, in display order
EXPORT_COLUMNS = [
    "campus",
    "program",
    "school_year",
    "semester",
    "ue",
    "module",
    "teacher",
    "section",
    "category",
    "question_type",
    "question_id",
    "question_text_fr",
    "question_text_en",
    "option_id",
    "option_text_fr",
    "option_text_en",
    "is_positive",
    "submission_id",
    "answer_value",
]


SORT_COLUMNS = [
    "campus",
    "program",
    "school_year",
    "semester",
    "section",
    "ue",
    "module",
    "teacher",
    "question_id",
    "submission_id",
]

SORT_ASCENDING = [
    True,  # campus: A to Z
    True,  # program: A to Z
    True,  # school_year: A to Z
    True,  # semester: A to Z
    True,  # section: A to Z
    True,  # ue: A to Z
    True,  # module: A to Z
    True,  # teacher: A to Z
    True,  # question_id: smallest to largest
    True,  # submission_id: smallest to largest
]


def _safe_filename(value: str) -> str:
    """Cleans a value for use in a file name.

    Replaces any non-alphanumeric character with an underscore, to avoid
    invalid or dangerous file names.
    """
    value = value or "export"
    value = re.sub(r"[^a-zA-Z0-9_-]+", "_", value)
    return value.strip("_")


def generate_csv_response(survey_obj) -> Response:
    """
    Converts the FullSurvey object to CSV with Pandas and returns a FastAPI Response.
    The rows are sorted by the requested business rule.
    """
    records = survey_obj.to_flat_dataframe_records()
    df = pd.DataFrame(records) if records else pd.DataFrame()

    # Makes sure every expected column exists
    for col in EXPORT_COLUMNS:
        if col not in df.columns:
            df[col] = None

    # Makes sure IDs sort numerically
    for col in ["question_id", "option_id", "submission_id"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").astype("Int64")

    # Requested sort:
    # campus > program > school_year > semester > section > ue > module
    # > teacher > question_id > submission_id
    existing_sort_columns = []
    existing_sort_ascending = []

    for col, ascending in zip(SORT_COLUMNS, SORT_ASCENDING):
        if col in df.columns:
            existing_sort_columns.append(col)
            existing_sort_ascending.append(ascending)

    if existing_sort_columns:
        df = df.sort_values(
            by=existing_sort_columns,
            ascending=existing_sort_ascending,
            kind="stable",
            na_position="last",
        )

    # Order of the exported columns
    df = df[EXPORT_COLUMNS]

    csv_text = df.to_csv(index=False, sep=";")
    csv_bytes = csv_text.encode("utf-8-sig")

    campus = _safe_filename(getattr(survey_obj, "campus", "campus"))
    program = _safe_filename(getattr(survey_obj, "program", "program"))
    semester = _safe_filename(getattr(survey_obj, "semester", "semester"))
    school_year = _safe_filename(getattr(survey_obj, "school_year", "school_year"))

    filename = f"export_{campus}_{program}_{semester}_{school_year}.csv"

    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )
