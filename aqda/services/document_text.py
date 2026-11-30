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


# Return a fingerprint of a text (sha256 of its UTF-8 bytes, as hex).
def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()
