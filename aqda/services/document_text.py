"""The codeable text of a document: what codings point into."""

import hashlib


# Return the text codings refer to: the transcript of an audio document, else its content.
# An image has none: its content is the stored picture (a base64 data address), not text.
def codeable_text(document) -> str:
    if document["source_type"] == "audio":
        return document["transcript"] or ""
    if document["source_type"] == "image":
        return ""
    return document["content"] or ""


# A recording's `content` is its audio (a base64 data address), never text, and can be
# hundreds of megabytes. Queries that want a document's text select the column through this
# expression, so the audio stays in the database.
TEXT_CONTENT_SQL = "CASE WHEN source_type='audio' THEN '' ELSE content END AS content"

async def document_columns_sql(db) -> str:
    """The columns of the document table for a SELECT, with recordings' audio left out.

    Asked of the database each time, so a column added by a later version is never missed.
    """
    rows = await (await db.execute("PRAGMA table_info(document)")).fetchall()
    return ", ".join(
        TEXT_CONTENT_SQL if row["name"] == "content" else row["name"] for row in rows
    )


# Return a fingerprint of a text (sha256 of its UTF-8 bytes, as hex).
def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
