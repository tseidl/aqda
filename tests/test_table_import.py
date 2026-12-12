import io
from datetime import datetime

import pytest
from fastapi import HTTPException
from openpyxl import Workbook
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.routers import documents, projects


def upload(data: bytes, name: str) -> UploadFile:
    return UploadFile(filename=name, file=io.BytesIO(data))


# A German-Excel style export: UTF-8 with BOM, semicolons, a quoted multi-line answer,
# a repeated and an empty header, a blank line, and a row without an answer.
SURVEY_CSV = (
    "﻿id;answer;group;group;\n"
    "r1;\"I moved here for work.\nThen I stayed.\";A;x;\n"
    "\n"
    "r2;;B;y;\n"
    ";Short one;A;;\n"
).encode("utf-8")


def make_xlsx() -> bytes:
    workbook = Workbook()
    first = workbook.active
    first.title = "Notes"
    first.append(["only"])
    first.append(["ignored"])
    second = workbook.create_sheet("Responses")
    second.append(["respondent", "age", "date", "response"])
    second.append(["P1", 34.0, datetime(2026, 5, 1), "A long answer about the town."])
    second.append(["P2", 51, datetime(2026, 5, 2, 14, 30), "Another answer."])
    buf = io.BytesIO()
    workbook.save(buf)
    return buf.getvalue()


@pytest.mark.asyncio
async def test_csv_preview_detects_delimiter_headers_and_text_column():
    preview = await documents.preview_table(file=upload(SURVEY_CSV, "survey.csv"), sheet=None, skip_rows=None)
    assert preview["columns"] == ["id", "answer", "group", "group (2)"]
    assert preview["row_count"] == 3
    assert preview["rows"][0][1] == "I moved here for work.\nThen I stayed."
    assert preview["suggested_text_column"] == "answer"
    assert preview["sheets"] == []


@pytest.mark.asyncio
async def test_csv_import_creates_one_document_per_row_with_variables(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "csv")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Survey"))

    result = await documents.import_table(
        project_id=project["id"],
        file=upload(SURVEY_CSV, "survey.csv"),
        text_column="answer",
        name_column="id",
        variable_columns='["group", "group (2)", "answer"]',
        sheet=None,
        skip_rows=0,
    )
    assert result["imported"] == 2 and result["skipped_empty"] == 1

    docs = await documents.list_documents(project["id"])
    by_text = {
        (await documents.get_document(d["id"]))["content"]: d for d in docs
    }
    first = by_text["I moved here for work.\nThen I stayed."]
    assert first["name"] == "r1"
    assert first["variables"] == {"group": "A", "group (2)": "x"}
    # An empty name cell falls back to the file name and row number; empty values are not stored.
    second = by_text["Short one"]
    assert second["name"] == "survey – row 3"
    assert second["variables"] == {"group": "A"}

    with pytest.raises(HTTPException) as missing:
        await documents.import_table(
            project_id=project["id"], file=upload(SURVEY_CSV, "survey.csv"),
            text_column="nope", name_column=None, variable_columns="[]", sheet=None, skip_rows=0,
        )
    assert missing.value.status_code == 400

    with pytest.raises(HTTPException) as empty:
        await documents.import_table(
            project_id=project["id"], file=upload(b"id,answer\n1,\n2,\n", "blank.csv"),
            text_column="answer", name_column=None, variable_columns="[]", sheet=None, skip_rows=0,
        )
    assert empty.value.status_code == 400
    # A refused import adds nothing.
    assert len(await documents.list_documents(project["id"])) == 2

    await projects.delete_project(project["id"])
    with pytest.raises(HTTPException) as gone:
        await documents.import_table(
            project_id=project["id"], file=upload(SURVEY_CSV, "survey.csv"),
            text_column="answer", name_column=None, variable_columns="[]", sheet=None, skip_rows=0,
        )
    assert gone.value.status_code == 404


@pytest.mark.asyncio
async def test_xlsx_import_reads_chosen_sheet_and_formats_cells(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "xlsx")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Excel"))
    data = make_xlsx()

    preview = await documents.preview_table(file=upload(data, "study.xlsx"), sheet=None, skip_rows=None)
    assert preview["sheets"] == ["Notes", "Responses"] and preview["sheet"] == "Notes"
    preview = await documents.preview_table(file=upload(data, "study.xlsx"), sheet="Responses", skip_rows=None)
    assert preview["rows"][0] == ["P1", "34", "2026-05-01", "A long answer about the town."]
    assert preview["rows"][1][2] == "2026-05-02 14:30:00"
    assert preview["suggested_text_column"] == "response"

    result = await documents.import_table(
        project_id=project["id"], file=upload(data, "study.xlsx"),
        text_column="response", name_column=None,
        variable_columns='["respondent", "age"]', sheet="Responses", skip_rows=0,
    )
    assert result["imported"] == 2
    docs = sorted(await documents.list_documents(project["id"]), key=lambda d: d["name"])
    assert [d["name"] for d in docs] == ["study – row 1", "study – row 2"]
    assert docs[0]["variables"] == {"respondent": "P1", "age": "34"}


# A Qualtrics export: question wording and import IDs below the column names.
QUALTRICS_CSV = (
    'ResponseId,Q1,Q2\n'
    '"Response ID","Why did you move here?","Age"\n'
    '"{""ImportId"":""_recordId""}","{""ImportId"":""QID1_TEXT""}","{""ImportId"":""QID2""}"\n'
    'R_1,For work.,34\n'
    'R_2,For family.,51\n'
).encode("utf-8")


@pytest.mark.asyncio
async def test_survey_header_rows_are_skipped(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "skip")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Qualtrics"))

    preview = await documents.preview_table(
        file=upload(QUALTRICS_CSV, "qualtrics.csv"), sheet=None, skip_rows=None
    )
    assert preview["skip_rows"] == 2 and preview["skip_rows_suggested"]
    assert preview["row_count"] == 2 and preview["rows"][0][0] == "R_1"
    # The researcher's own number overrides the suggestion.
    preview = await documents.preview_table(
        file=upload(QUALTRICS_CSV, "qualtrics.csv"), sheet=None, skip_rows=0
    )
    assert preview["row_count"] == 4 and not preview["skip_rows_suggested"]
    # Ordinary tables skip nothing unless asked.
    plain = await documents.preview_table(file=upload(SURVEY_CSV, "survey.csv"), sheet=None, skip_rows=None)
    assert plain["skip_rows"] == 0

    result = await documents.import_table(
        project_id=project["id"], file=upload(QUALTRICS_CSV, "qualtrics.csv"),
        text_column="Q1", name_column="ResponseId", variable_columns='["Q2"]',
        sheet=None, skip_rows=2,
    )
    assert result["imported"] == 2
    docs = {d["name"]: d for d in await documents.list_documents(project["id"])}
    assert sorted(docs) == ["R_1", "R_2"] and docs["R_1"]["variables"] == {"Q2": "34"}

    with pytest.raises(HTTPException) as too_many:
        await documents.preview_table(file=upload(QUALTRICS_CSV, "qualtrics.csv"), sheet=None, skip_rows=9)
    assert too_many.value.status_code == 400 and "skipping 9" in too_many.value.detail


@pytest.mark.asyncio
async def test_spreadsheets_in_a_file_import_point_to_the_table_import(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "bulk")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Bulk"))
    result = await documents.upload_documents_bulk(
        project_id=project["id"],
        files=[
            upload(b"plain text", "note.txt"),
            upload(SURVEY_CSV, "survey.csv"),
            upload(b"\xd0\xcf\x11\xe0", "old.xls"),
        ],
    )
    assert [d["name"] for d in result["documents"]] == ["note.txt"]
    assert {s["name"]: s["reason"] for s in result["skipped"]} == {
        "survey.csv": documents.TABLE_MESSAGE,
        "old.xls": documents.OLD_EXCEL_MESSAGE,
    }


# A whole interview or report in one cell exceeds the CSV reader's default cell limit.
@pytest.mark.asyncio
async def test_table_import_accepts_very_long_cells(tmp_path, use_data_dir):
    use_data_dir(tmp_path / "long-cell")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Reports"))
    report = "A long report. " * 12_000  # 180,000 characters
    data = f'id,text\nr1,"{report}"\nr2,Short\n'.encode()
    result = await documents.import_table(
        project_id=project["id"], file=upload(data, "reports.csv"), text_column="text",
        name_column="id", variable_columns="[]", sheet=None, skip_rows=0,
    )
    assert result["imported"] == 2
    first = await documents.get_document(result["first_document_id"])
    assert first["content"] == report.strip()


# A tab-separated file without quoting: a cell that begins with a quotation mark must not
# swallow the rows after it. A file that does use quoting is still read as quoted.
def test_tsv_with_a_stray_quotation_mark_keeps_its_rows():
    from aqda.routers.documents import _decode_text_bytes
    from aqda.services.tables import read_table

    stray = 'id\ttext\n1\t"Well, I said no\n2\tSecond answer\n3\tThird "quoted" answer\n4\tFourth\n'
    headers, rows, _ = read_table("answers.tsv", stray.encode(), _decode_text_bytes)
    assert headers == ["id", "text"]
    assert [row[0] for row in rows] == ["1", "2", "3", "4"]
    assert rows[0][1] == '"Well, I said no' and rows[2][1] == 'Third "quoted" answer'

    quoted = 'id\ttext\n1\t"Two lines\nin one cell"\n2\t"She said ""no"""\n'
    _, rows, _ = read_table("answers.tsv", quoted.encode(), _decode_text_bytes)
    assert [row[1] for row in rows] == ["Two lines\nin one cell", 'She said "no"']


# Empty rows above the header are not taken for the header.
def test_empty_rows_above_the_header_are_skipped():
    from aqda.routers.documents import _decode_text_bytes
    from aqda.services.tables import read_table

    headers, rows, _ = read_table("t.csv", b",\n,\nname,text\nA,first\n", _decode_text_bytes)
    assert headers == ["name", "text"] and rows == [["A", "first"]]


# More shapes of tab-separated files: stray quotation marks that happen to pair up across
# rows, a quoted file with a harmless quirk, and a tab-separated file named .csv.
def test_tab_separated_files_with_awkward_quotation_marks():
    from aqda.routers.documents import _decode_text_bytes
    from aqda.services.tables import read_table

    # The opening mark in row 1 and the closing one in row 3 would make one cell of three rows.
    paired = 'id\ttext\n1\t"Start\n2\tMiddle\n3\tEnd"\n'
    _, rows, _ = read_table("a.tsv", paired.encode(), _decode_text_bytes)
    assert [row[0] for row in rows] == ["1", "2", "3"]

    # A properly quoted file stays quoted although one cell has a space after its closing
    # mark: its two-line cell is one cell.
    quirk = 'id\ttext\n1\t"Hello" \n2\t"Two lines\nin one cell"\n'
    _, rows, _ = read_table("b.tsv", quirk.encode(), _decode_text_bytes)
    assert len(rows) == 2 and rows[1][1] == "Two lines\nin one cell"

    # Tab-separated content in a file called .csv gets the same care.
    named_csv = 'id\ttext\n1\t"Well, I said no\n2\tSecond\n3\tThird "x" y\n'
    _, rows, _ = read_table("c.csv", named_csv.encode(), _decode_text_bytes)
    assert [row[0] for row in rows] == ["1", "2", "3"]


# A properly quoted tab-separated file may hold a cell with both a tab and a line break (an
# answer pasted from elsewhere, quoted by the spreadsheet program as the format asks). Its
# lines are pieces of one cell, not rows of the table, and it stays one cell.
def test_a_quoted_cell_with_a_tab_and_a_line_break_stays_one_cell():
    from aqda.routers.documents import _decode_text_bytes
    from aqda.services.tables import read_table

    quoted = (
        'id\ttext\tgroup\n'
        '1\t"Line one\tpasted\nline two"\tA\n'
        '2\t"She said ""no""\tand left\r\n\r\nLater she came back"\tB\n'
        '3\tplain\tA\n'
    )
    headers, rows, _ = read_table("answers.tsv", quoted.encode(), _decode_text_bytes)
    assert headers == ["id", "text", "group"]
    assert [row[0] for row in rows] == ["1", "2", "3"]
    assert rows[0][1] == "Line one\tpasted\nline two" and rows[0][2] == "A"
    assert rows[1][1].startswith('She said "no"\tand left') and rows[1][2] == "B"

    # The same in a tab-separated file named .csv.
    _, rows, _ = read_table("answers.csv", quoted.encode(), _decode_text_bytes)
    assert [row[0] for row in rows] == ["1", "2", "3"]

    # Without quoting, a stray mark that runs to the end of the file swallows the rows after
    # it, also in a table where a line lacks its last cell: those are read as rows.
    stray = 'id\ttext\tgroup\n1\tfine\tA\n2\t"Well\tB\n3\tthird\n4\tfourth\tB\n'
    _, rows, _ = read_table("stray.tsv", stray.encode(), _decode_text_bytes)
    assert [row[0] for row in rows] == ["1", "2", "3", "4"] and rows[1][1] == '"Well'
    assert rows[2] == ["3", "third", ""]

    # A pasted dialogue with a tab after each speaker happens to look like rows of the
    # table. Another cell of the file shows that it uses quoting, so it stays one cell.
    dialogue = 'id\ttext\tgroup\n1\t"Q:\tWhy?\nA:\tTime."\tA\n2\t"several\nlines"\tB\n'
    _, rows, _ = read_table("dialogue.tsv", dialogue.encode(), _decode_text_bytes)
    assert len(rows) == 2 and rows[0][1] == "Q:\tWhy?\nA:\tTime." and rows[1][2] == "B"

    # The usual number of cells is taken from the ordinary rows, not from the cell in doubt.
    pieces = 'id\ttext\tgroup\n1\t"first\nA:\tsecond\nlast"\tA\n2\tordinary\tB\n'
    _, rows, _ = read_table("pieces.tsv", pieces.encode(), _decode_text_bytes)
    assert len(rows) == 2 and rows[0][1] == "first\nA:\tsecond\nlast"


# An empty spreadsheet file (a cloud placeholder that is not downloaded) gets the same hint
# as other empty files.
@pytest.mark.asyncio
async def test_an_empty_table_file_is_refused_with_a_hint():
    with pytest.raises(HTTPException) as refused:
        await documents._read_table_upload(upload(b"", "answers.xlsx"))
    assert refused.value.status_code == 400 and "0 bytes" in refused.value.detail
