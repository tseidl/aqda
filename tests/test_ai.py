import io

import httpx
import pytest
from fastapi import HTTPException
from starlette.datastructures import UploadFile

import aqda.db as db_module
from aqda.routers import ai, codes, codings, documents, projects

from aqda.routers.ai import MIN_OUTLIER_SEGMENTS, _finalize_suggestions, _outlier_cutoff

TEXT = "First sentence here. Second sentence follows. Third one closes. Fourth is last."


def test_finalize_suggestions_snaps_then_filters_duplicates_and_coded_spans():
    results = [
        # Both chunks cut through the second sentence and snap to the same span.
        {"document_id": 1, "start_pos": 27, "end_pos": 40, "text": "sentence foll", "similarity": 0.9},
        {"document_id": 1, "start_pos": 21, "end_pos": 44, "text": "Second sentence follows", "similarity": 0.8},
        # Snaps to the third sentence, which already carries this code.
        {"document_id": 1, "start_pos": 47, "end_pos": 60, "text": "hird one clos", "similarity": 0.7},
        {"document_id": 1, "start_pos": 66, "end_pos": 70, "text": "urth", "similarity": 0.6},
        # No document text any more (deleted or excluded from AI meanwhile): dropped.
        {"document_id": 2, "start_pos": 0, "end_pos": 5, "text": "hello", "similarity": 0.5},
    ]
    existing = {1: [(50, 55)]}

    texts = {1: TEXT}
    final = _finalize_suggestions(results, texts.get, existing, top_k=10)
    assert [(r["start_pos"], r["end_pos"], r["text"]) for r in final] == [
        (21, 45, "Second sentence follows."),
        (64, 79, "Fourth is last."),
    ]
    assert [r["similarity"] for r in final] == [0.9, 0.6]
    assert len(_finalize_suggestions(results, texts.get, existing, top_k=1)) == 1


def test_outlier_cutoff_adapts_to_each_code():
    assert _outlier_cutoff([0.8] * (MIN_OUTLIER_SEGMENTS - 1)) is None

    consistent = [0.79, 0.80, 0.75, 0.81, 0.75, 0.78]
    cutoff = _outlier_cutoff(consistent)
    assert cutoff is not None
    assert not [s for s in consistent if s < cutoff]

    with_outlier = consistent + [0.56]
    cutoff = _outlier_cutoff(with_outlier)
    assert [s for s in with_outlier if s < cutoff] == [0.56]


def test_paragraph_chunking_keeps_lines_intact():
    from aqda.routers.ai import _chunk_text

    text = "Interviewer: Hi.\n\n  Respondent: " + "word " * 150 + "\nShort.\n"
    chunks = _chunk_text(text, chunk_size=500, overlap=50, mode="paragraph")
    assert chunks[0] == {"text": "Interviewer: Hi.", "start": 0, "end": 16}
    assert chunks[-1]["text"] == "Short."
    assert len(chunks) > 3  # the long turn still falls back to fixed windows
    for chunk in chunks:
        assert "\n" not in chunk["text"]
        assert text[chunk["start"]:chunk["end"]].strip() == chunk["text"]


# Topic Search shows chunks as they are: none may start or end inside a word.
def test_chunks_start_and_end_at_word_or_sentence_boundaries():
    from aqda.routers.ai import _chunk_text

    sentences = [
        "The plant has a future if the investment actually comes.",
        "I am not sure it will, though!",
        "Do you think the owners care?",
        "Nobody in the works council believes the announcements any more, because we have "
        "heard them three times before and each time the money went somewhere else instead.",
        "Über die Zukunft 🙂 spricht hier niemand mehr.",
    ]
    text = " ".join(sentences * 8)
    words = set(text.split())
    for chunk_size, overlap in [(500, 50), (200, 50), (200, 150), (120, 100), (100, 0)]:
        chunks = _chunk_text(text, chunk_size, overlap)
        assert len(chunks) > 3
        for chunk in chunks:
            # Offsets are code points (Python string indices) and enclose the text exactly.
            assert text[chunk["start"]:chunk["end"]] == chunk["text"]
            assert len(chunk["text"]) <= chunk_size
            pieces = chunk["text"].split()
            assert pieces[0] in words and pieces[-1] in words, chunk["text"]
        # Nothing is left out between two chunks, and every chunk moves forward.
        for before, after in zip(chunks, chunks[1:]):
            assert before["start"] < after["start"] <= before["end"] + 1
        assert chunks[0]["start"] == 0 and chunks[-1]["end"] == len(text)

    # With sentences shorter than the chunk, every chunk starts with a sentence.
    starts = tuple(sentences)
    assert all(chunk["text"].startswith(starts) for chunk in _chunk_text(text, 500, 50))
    # An overlap that holds a whole sentence repeats that sentence, not a fragment of one.
    overlapping = _chunk_text(text, 500, 200)
    assert any(after["start"] < before["end"] for before, after in zip(overlapping, overlapping[1:]))
    assert all(chunk["text"].startswith(starts) for chunk in overlapping)


# The chunker once looped forever when the overlap reached back to the chunk's own start.
@pytest.mark.parametrize("chunk_size, overlap", [(10, 9), (5, 50), (3, 2), (1, 0), (0, 0), (50, 49)])
def test_chunker_always_moves_forward(chunk_size, overlap):
    from aqda.routers.ai import _chunk_text

    for text in ["word " * 40, "Short. " * 30, "a" * 120, "字" * 120, "x\n\n\n" * 20, " " * 50, ""]:
        chunks = _chunk_text(text, chunk_size, overlap)
        assert len(chunks) <= len(text)
        starts = [chunk["start"] for chunk in chunks]
        assert starts == sorted(set(starts))
        for chunk in chunks:
            assert text[chunk["start"]:chunk["end"]] == chunk["text"]


# Models write Markdown whatever the prompt says; the researcher reads plain text.
def test_markdown_is_removed_from_model_answers():
    from aqda.routers.ai import LENGTH_LIMIT_NOTE, _plain_text

    answer = (
        "### **Key patterns**\n\n"
        "Workers show **ritualistic engagement** with *formal* consultation and "
        "__distrust__ of _management_.\n\n"
        "* **Hollow promises:** announcements are `empty`.\n"
        "- The variable works_council_role and 2 * 3 * 4 stay as they are.\n\n"
        "---\n\n"
        "1. A numbered line stays.\n\n\n\n"
        "The answer was cut **short"
    )
    assert _plain_text(answer) == (
        "Key patterns\n\n"
        "Workers show ritualistic engagement with formal consultation and "
        "distrust of management.\n\n"
        "- Hollow promises: announcements are empty.\n"
        "- The variable works_council_role and 2 * 3 * 4 stay as they are.\n\n"
        "1. A numbered line stays.\n\n"
        "The answer was cut short"
    )
    assert _plain_text("Plain answer." + LENGTH_LIMIT_NOTE) == "Plain answer." + LENGTH_LIMIT_NOTE


@pytest.mark.asyncio
async def test_cancel_flag_stops_the_next_embedding_batch():
    from fastapi import HTTPException

    from aqda.routers.ai import _begin_cancellable_task, _check_cancelled, cancel_ai_task

    first = _begin_cancellable_task()
    _check_cancelled(first)  # a fresh task is not cancelled
    await cancel_ai_task()
    with pytest.raises(HTTPException) as stopped:
        _check_cancelled(first)
    assert stopped.value.status_code == 409
    second = _begin_cancellable_task()
    _check_cancelled(second)  # a task started after the cancel is unaffected
    with pytest.raises(HTTPException):
        _check_cancelled(first)  # ... and the cancelled one stays cancelled


# A failed batch must not turn a partial search or consistency check into success.
@pytest.mark.asyncio
@pytest.mark.parametrize("operation", ["search", "consistency"])
@pytest.mark.parametrize("failed_batch", [1, 2, None])
async def test_embedding_failure_is_reported(
    tmp_path, use_data_dir, monkeypatch, operation, failed_batch,
):
    use_data_dir(tmp_path / "embedding-failure")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Embeddings"))
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    document = await documents.upload_document(
        project_id=project["id"],
        file=UploadFile(filename="interview.txt", file=io.BytesIO(b"x" * 6000)),
    )
    for start in range(11):
        await codings.create_coding(codings.CodingCreate(
            document_id=document["id"], code_id=code["id"],
            start_pos=start, end_pos=start + 1, selected_text="x",
        ))

    calls = 0

    # Simulate a model failure after zero or one successful embedding batches.
    async def embed(text, model, ollama_url):
        nonlocal calls
        if isinstance(text, str):
            return [1.0, 0.0]
        calls += 1
        if calls == failed_batch:
            raise httpx.ReadTimeout("Model timed out")
        return [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_embed", embed)

    # Exercise both public handlers with the same corpus and simulated model.
    async def run():
        if operation == "search":
            return await ai.find_similar(ai.SimilarSearchRequest(
                project_id=project["id"], query="theme", embedding_model="test-model",
            ))
        return await ai.consistency_check(ai.ConsistencyCheckRequest(
            project_id=project["id"], embedding_model="test-model",
        ))

    if failed_batch is None:
        result = await run()
        if operation == "search":
            assert len(result) == 10
            assert {row["document_id"] for row in result} == {document["id"]}
        else:
            assert result["results"][0]["segment_count"] == 11
            assert result["results"][0]["outliers"] == []
        assert calls == 2
        return

    with pytest.raises(HTTPException) as failure:
        await run()
    assert failure.value.status_code == 502
    assert "embedding failed" in failure.value.detail
    assert calls == failed_batch
    assert not ai._embedding_progress["active"]


# A successful HTTP response must still contain one embedding per requested input.
@pytest.mark.asyncio
@pytest.mark.parametrize("returned", [0, 1])
async def test_incomplete_embedding_response_is_rejected(monkeypatch, returned):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"embeddings": [[1.0, 0.0]] * returned})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(ValueError, match="incomplete embedding batch"):
            await ai._ollama_embed(["first", "second"], "test-model", "http://ollama.test")


def test_fit_passages_spreads_a_deterministic_subset():
    from aqda.routers.ai import _estimate_tokens, _fit_passages

    passages = ["passage " + "word " * 30 for _ in range(40)]
    assert _fit_passages(passages[:3], 10_000) == [0, 1, 2]

    each = _estimate_tokens(passages[0])
    chosen = _fit_passages(passages, budget_tokens=each * 10)
    assert len(chosen) == 10
    assert chosen[0] < 5 and chosen[-1] > 34  # spread over the whole list, not its start
    assert _fit_passages(passages, budget_tokens=each * 10) == chosen

    # A long passage in the middle is skipped instead of blocking the short ones around it.
    short, long = "tiny", "long " * 100
    cost = _estimate_tokens(short)
    assert _fit_passages([short, short, long, short, short], budget_tokens=2 * cost) == [1, 4]

    with pytest.raises(HTTPException) as too_long:
        _fit_passages(["x" * 3000], budget_tokens=10)
    assert too_long.value.status_code == 422


def test_token_estimate_is_generous_for_digits_and_other_scripts():
    from aqda.routers.ai import _estimate_tokens

    assert _estimate_tokens("interview") == 9 // 3 + 1
    assert _estimate_tokens("2024-09-22") == 10 + 1
    assert _estimate_tokens("访谈记录") == 8 + 1


# Ollama cuts prompts beyond its window silently, so the window must be set explicitly.
@pytest.mark.asyncio
async def test_generation_sets_the_context_window(monkeypatch):
    import json

    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        return httpx.Response(200, json={"response": "ok"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        assert await ai._ollama_generate("prompt", "model", "http://ollama.test") == "ok"
    assert seen["options"] == {
        "num_ctx": ai.LLM_CONTEXT_TOKENS, "num_predict": ai.LLM_RESPONSE_TOKENS,
    }
    # ... and the model is kept in memory beyond Ollama's five minutes.
    assert seen["keep_alive"] == ai.OLLAMA_KEEP_ALIVE


# An answer cut off at the length limit says so instead of looking complete.
@pytest.mark.asyncio
async def test_answer_at_the_length_limit_is_marked(monkeypatch):
    transport = httpx.MockTransport(
        lambda request: httpx.Response(200, json={"response": "Partial", "done_reason": "length"})
    )
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        answer = await ai._ollama_generate("prompt", "model", "http://ollama.test", think=True)
    assert answer == "Partial" + ai.LENGTH_LIMIT_NOTE


async def _project_with_excluded_guide(tmp_path, use_data_dir):
    """A code applied in an interview and in an excluded document of example quotes."""
    use_data_dir(tmp_path / "exclusion")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Exclusion"))
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Trust"))
    interview = await documents.upload_document(
        project_id=project["id"],
        file=UploadFile(filename="interview.txt", file=io.BytesIO(
            b"Interview passage one. Interview passage two. Uncoded remainder here."
        )),
    )
    guide = await documents.upload_document(
        project_id=project["id"],
        file=UploadFile(filename="examples.txt", file=io.BytesIO(b"Guide example quote.")),
    )
    for start, text in [(0, "Interview passage one."), (23, "Interview passage two.")]:
        await codings.create_coding(codings.CodingCreate(
            document_id=interview["id"], code_id=code["id"],
            start_pos=start, end_pos=start + len(text), selected_text=text,
        ))
    await codings.create_coding(codings.CodingCreate(
        document_id=guide["id"], code_id=code["id"],
        start_pos=0, end_pos=20, selected_text="Guide example quote.",
    ))
    await documents.set_ai_exclusions(documents.AiExclusionUpdate(
        project_id=project["id"], excluded_ids=[guide["id"]],
        listed_ids=[interview["id"], guide["id"]],
    ))
    return project, code


# Excluded documents are ignored by every AI feature, including as coded examples.
@pytest.mark.asyncio
async def test_excluded_documents_are_ignored_by_every_ai_feature(
    tmp_path, use_data_dir, monkeypatch,
):
    project, code = await _project_with_excluded_guide(tmp_path, use_data_dir)
    prompts = []

    async def generate(prompt, model, ollama_url, system="", think=False, task=None):
        prompts.append(system + prompt)
        if "Return ONLY valid JSON" in prompt:
            return '{"groups": [], "standalone": ["Trust"]}'
        return "**Trust** is *earned*, as Passage 1 shows."

    embedded = []

    async def embed(text, model, ollama_url):
        embedded.extend([text] if isinstance(text, str) else text)
        return [1.0, 0.0] if isinstance(text, str) else [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_generate", generate)
    monkeypatch.setattr(ai, "_ollama_embed", embed)
    ids = {"project_id": project["id"], "code_id": code["id"]}

    summary = await ai.summarize_code(ai.SummarizeCodeRequest(**ids, llm_model="m"))
    definition = await ai.generate_definition(ai.GenerateDefinitionRequest(**ids, llm_model="m"))
    hierarchy = await ai.suggest_hierarchy(
        ai.HierarchySuggestRequest(project_id=project["id"], llm_model="m")
    )
    consistency = await ai.consistency_check(
        ai.ConsistencyCheckRequest(**ids, embedding_model="m")
    )
    suggestions = await ai.suggest_codings(ai.AutoCodeRequest(**ids, embedding_model="m"))

    assert len(prompts) == 3
    for prompt in prompts:
        assert "Interview passage one." in prompt
        assert "Guide example" not in prompt
    assert '"Trust" (2 segments)' in prompts[2]
    # A summary without a length limit runs to a thousand words and takes minutes.
    assert f"Write at most {ai.SUMMARY_MAX_WORDS} words." in prompts[0]
    # Passages are labelled with their document, not with a number the researcher never
    # sees, and Markdown the model writes anyway is removed from what the researcher reads.
    assert 'From the document "interview.txt": "Interview passage one."' in prompts[0]
    for prompt in prompts:
        assert "Passage 1" not in prompt and '1. "' not in prompt
    assert ai.PLAIN_TEXT_INSTRUCTION in prompts[0] and ai.PLAIN_TEXT_INSTRUCTION in prompts[1]
    assert summary["summary"] == "Trust is earned, as Passage 1 shows."
    assert definition["definition"] == "Trust is earned, as Passage 1 shows."
    assert all("Guide example" not in text for text in embedded)
    assert any("Interview passage one." in text for text in embedded)
    assert (summary["segment_count"], summary["total_segments"]) == (2, 2)
    assert (definition["segment_count"], definition["total_segments"]) == (2, 2)
    assert (hierarchy["codes_included"], hierarchy["code_count"]) == (1, 1)
    assert hierarchy["examples_included"] is True
    assert hierarchy["answer_truncated"] is False
    assert hierarchy["standalone"] == ["Trust"]
    assert consistency["results"][0]["segment_count"] == 2
    assert all("Guide" not in s["text"] for s in suggestions)


# A summary over more passages than fit reports how many the model actually read.
@pytest.mark.asyncio
async def test_summary_reports_the_passages_it_used(tmp_path, use_data_dir, monkeypatch):
    use_data_dir(tmp_path / "coverage")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Coverage"))
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    sentence = "This participant talks at length about the theme in question. " * 8
    document = await documents.upload_document(
        project_id=project["id"],
        file=UploadFile(filename="long.txt", file=io.BytesIO((sentence * 60).encode())),
    )
    for index in range(60):
        start = index * len(sentence)
        await codings.create_coding(codings.CodingCreate(
            document_id=document["id"], code_id=code["id"],
            start_pos=start, end_pos=start + len(sentence), selected_text=sentence,
        ))
    prompts = []

    async def generate(prompt, model, ollama_url, system="", think=False, task=None):
        prompts.append(system + prompt)
        return "summary"

    monkeypatch.setattr(ai, "_ollama_generate", generate)
    result = await ai.summarize_code(ai.SummarizeCodeRequest(
        project_id=project["id"], code_id=code["id"], llm_model="m",
    ))
    used = result["segment_count"]
    assert result["total_segments"] == 60
    assert 0 < used < 60
    assert f"Here are {used} of 60 coded passages" in prompts[0]
    assert ai._estimate_tokens(prompts[0]) <= ai.LLM_CONTEXT_TOKENS - ai.LLM_RESPONSE_TOKENS


def _stream_client(lines, status=200):
    """An HTTP client whose Ollama answers with the given newline-delimited JSON objects."""
    import json

    body = "".join(json.dumps(line) + "\n" for line in lines).encode()
    return httpx.AsyncClient(transport=httpx.MockTransport(
        lambda request: httpx.Response(status, content=body)
    ))


# The answer is read as a stream, so long answers are not cut off by a total time limit.
@pytest.mark.asyncio
async def test_generation_joins_a_streamed_answer(monkeypatch):
    lines = [
        {"thinking": "Let me see", "done": False},
        {"response": "Two wor", "done": False},
        {"response": "ds here.", "done": False},
        {"response": "", "done": True, "done_reason": "stop", "load_duration": 2_000_000_000,
         "prompt_eval_count": 40, "prompt_eval_duration": 500_000_000, "eval_count": 9,
         "eval_duration": 1_500_000_000, "total_duration": 4_000_000_000},
    ]
    async with _stream_client(lines) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        answer = await ai._ollama_generate("prompt", "model", "http://ollama.test", think=True)
    assert answer == "Two words here."
    progress = await ai.generation_progress()
    assert progress["active"] is False and progress["words"] == 3
    assert ai._count_words("ds here.", *ai._count_words("Two wor", 0, False)) == (3, True)
    # Where the time went, for the line under the answer.
    assert ai._last_generation["panel"] == {
        "load_seconds": 2.0, "prompt_tokens": 40, "prompt_seconds": 0.5,
        "answer_tokens": 9, "answer_seconds": 1.5, "total_seconds": 4.0, "reasoned": True,
    }


# Failures reach the researcher with a reason: Ollama's own message, or a named timeout.
@pytest.mark.asyncio
async def test_generation_failures_carry_a_reason(monkeypatch):
    async with _stream_client([{"error": "model 'missing' not found"}], status=404) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(HTTPException) as unknown_model:
            await ai._generate_or_fail("prompt", "missing", "http://ollama.test", "", False, 10**9)
    assert "model 'missing' not found" in unknown_model.value.detail

    def silent(request):
        raise httpx.ReadTimeout("")

    async with httpx.AsyncClient(transport=httpx.MockTransport(silent)) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(HTTPException) as timed_out:
            await ai._generate_or_fail("prompt", "model", "http://ollama.test", "", False, 10**9)
    assert timed_out.value.status_code == 504
    assert "did not respond" in timed_out.value.detail
    assert (await ai.generation_progress())["active"] is False


# Cancel stops a generation at the next word instead of letting the model finish unseen.
@pytest.mark.asyncio
async def test_cancel_stops_a_running_generation(monkeypatch):
    task = ai._begin_cancellable_task()

    async def answer():
        yield b'{"response": "First", "done": false}\n'
        await ai.cancel_ai_task()
        yield b'{"response": " second", "done": false}\n'
        yield b'{"response": "", "done": true}\n'

    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=answer()))
    async with httpx.AsyncClient(transport=transport) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(HTTPException) as cancelled:
            await ai._generate_or_fail("prompt", "model", "http://ollama.test", "", False, task)
    assert cancelled.value.status_code == 409


# Valid JSON in a slightly different shape must not reach the interface as it is.
def test_hierarchy_answer_is_brought_into_shape():
    from aqda.routers.ai import _normalise_hierarchy

    answer = {
        "groups": [
            {"suggested_parent": "**Institutions**", "description": "d", "codes": ["Trust", 7, ""]},
            {"suggested_parent": "No codes"},
            {"children": ["Orphan"]},
            "not a group",
        ],
        "standalone": "Trust",
    }
    assert _normalise_hierarchy(answer) == {
        "groups": [
            {"suggested_parent": "Institutions", "description": "d", "children": ["Trust", "7"]}
        ],
        "standalone": [],
    }
    assert _normalise_hierarchy({"groups": {"a": 1}}) is None
    assert _normalise_hierarchy(["Trust"]) is None


# Many short documents (spreadsheet rows) share embedding requests instead of one each.
@pytest.mark.asyncio
async def test_short_documents_are_embedded_in_shared_batches(tmp_path, use_data_dir, monkeypatch):
    use_data_dir(tmp_path / "rows")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name="Rows"))
    for number in range(25):
        await documents.upload_document(
            project_id=project["id"],
            file=UploadFile(filename=f"row-{number:02d}.txt", file=io.BytesIO(
                f"Answer number {number}.".encode()
            )),
        )
    batches = []

    async def embed(text, model, ollama_url):
        if isinstance(text, str):
            return [1.0, 0.0]
        batches.append(len(text))
        return [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    request = ai.SimilarSearchRequest(
        project_id=project["id"], query="answer", embedding_model="m", top_k=50,
    )
    assert len(await ai.find_similar(request)) == 25
    assert batches == [10, 10, 5]
    assert len(await ai.find_similar(request)) == 25
    assert batches == [10, 10, 5]  # the second search finds every chunk in the cache


# A model split between graphics memory and processor is reported, so the panel can warn.
@pytest.mark.asyncio
async def test_loaded_models_report_their_processor_share(tmp_path, use_data_dir, monkeypatch):
    from aqda.routers import settings as settings_router

    use_data_dir(tmp_path / "loaded")
    await db_module.init_db()
    ps = {"models": [
        {"name": "fits:9b", "size": 6_000, "size_vram": 6_000, "context_length": 8192},
        {"name": "split:27b", "size": 20_000, "size_vram": 12_000, "context_length": 8192},
    ]}
    real_client = httpx.AsyncClient
    transport = httpx.MockTransport(lambda request: httpx.Response(200, json=ps))
    monkeypatch.setattr(
        settings_router.httpx, "AsyncClient", lambda **kwargs: real_client(transport=transport)
    )
    loaded = (await settings_router.loaded_ollama_models())["models"]
    assert [(m["name"], m["cpu_share"]) for m in loaded] == [("fits:9b", 0.0), ("split:27b", 0.4)]


# Reasoning counts towards the answer length; when it uses all of it, say so instead of
# returning an empty answer with a note.
@pytest.mark.asyncio
async def test_reasoning_that_uses_the_whole_answer_length_is_reported(monkeypatch):
    lines = [
        {"thinking": "Still thinking", "done": False},
        {"response": "", "done": True, "done_reason": "length"},
    ]
    async with _stream_client(lines) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(HTTPException) as no_answer:
            await ai._generate_or_fail("prompt", "model", "http://ollama.test", "", True, 10**9)
    assert no_answer.value.detail == ai.REASONING_ONLY_MESSAGE


# Before its first word the model sends nothing; a cancel must not wait for that word.
@pytest.mark.asyncio
async def test_cancel_does_not_wait_for_the_first_word(monkeypatch):
    import asyncio

    closed = []

    async def silent_model(prompt, model, ollama_url, system="", think=False, task=None):
        try:
            await asyncio.sleep(60)
        finally:
            closed.append(True)

    monkeypatch.setattr(ai, "_ollama_generate", silent_model)
    task = ai._begin_cancellable_task()
    running = asyncio.ensure_future(
        ai._generate_or_fail("prompt", "model", "http://ollama.test", "", False, task)
    )
    await asyncio.sleep(0.1)
    await ai.cancel_ai_task()
    with pytest.raises(HTTPException) as cancelled:
        await asyncio.wait_for(running, timeout=3)
    assert cancelled.value.status_code == 409
    assert closed == [True]


async def _project_with_documents(tmp_path, use_data_dir, texts, name="Review"):
    """A project with one text document per given text, named doc-0.txt, doc-1.txt, ..."""
    use_data_dir(tmp_path / "review")
    await db_module.init_db()
    project = await projects.create_project(projects.ProjectCreate(name=name))
    docs = [
        await documents.upload_document(
            project_id=project["id"],
            file=UploadFile(filename=f"doc-{number}.txt", file=io.BytesIO(text.encode())),
        )
        for number, text in enumerate(texts)
    ]
    return project, docs


def _recording_embed(seen):
    """A stand-in for Ollama's embedding that notes every text it is given."""
    async def embed(text, model, ollama_url):
        seen.extend([text] if isinstance(text, str) else text)
        return [1.0, 0.0] if isinstance(text, str) else [[1.0, 0.0] for _ in text]

    return embed


# Topic Search may add a code's definition to the query only for a code of this project
# that is not in the trash.
@pytest.mark.asyncio
async def test_search_refuses_a_code_in_the_trash_or_of_another_project(
    tmp_path, use_data_dir, monkeypatch,
):
    project, _ = await _project_with_documents(tmp_path, use_data_dir, ["Some interview text."])
    kept = await codes.create_code(codes.CodeCreate(
        project_id=project["id"], name="Trust", description="Kept definition",
    ))
    trashed = await codes.create_code(codes.CodeCreate(
        project_id=project["id"], name="Old", description="Trashed definition",
    ))
    await codes.delete_code(trashed["id"])
    other = await projects.create_project(projects.ProjectCreate(name="Other"))
    foreign = await codes.create_code(codes.CodeCreate(
        project_id=other["id"], name="Secret", description="Foreign definition",
    ))
    seen = []
    monkeypatch.setattr(ai, "_ollama_embed", _recording_embed(seen))

    # Run a search of the first project with the given code.
    async def search(code_id):
        return await ai.find_similar(ai.SimilarSearchRequest(
            project_id=project["id"], query="theme", code_id=code_id, embedding_model="m",
        ))

    for code in (trashed, foreign):
        with pytest.raises(HTTPException) as refused:
            await search(code["id"])
        assert refused.value.status_code == 404
    assert not any("definition" in text for text in seen)
    assert len(await search(kept["id"])) == 1
    assert "Trust: Kept definition\ntheme" in seen


# Some models want certain words before a query and before a passage. They are sent to the
# model but not shown to the researcher, and passages embedded without them are embedded anew.
@pytest.mark.asyncio
async def test_the_wording_a_model_asks_for_is_sent_but_not_shown(
    tmp_path, use_data_dir, monkeypatch,
):
    project, _ = await _project_with_documents(tmp_path, use_data_dir, ["Some interview text."])
    seen = []
    monkeypatch.setattr(ai, "_ollama_embed", _recording_embed(seen))

    async def search(model):
        seen.clear()
        return await ai.find_similar(ai.SimilarSearchRequest(
            project_id=project["id"], query="theme", embedding_model=model,
        ))

    def stored():
        conn = ai._sync_db()
        rows = conn.execute("SELECT model, chunk_text FROM embedding_cache ORDER BY model").fetchall()
        conn.close()
        return [tuple(row) for row in rows]

    bare = ["Some interview text.", "theme"]
    with monkeypatch.context() as earlier:
        earlier.setattr(ai, "_EMBEDDING_WORDING", {})
        await search("embeddinggemma-2:270m")
        assert seen == bare
    found = await search("embeddinggemma-2:270m")
    assert seen == [
        "title: none | text: Some interview text.", "task: search result | query: theme",
    ]
    assert [hit["text"] for hit in found] == ["Some interview text."]
    assert stored() == [("embeddinggemma-2:270m", "Some interview text.")]
    await search("embeddinggemma-2:270m")
    assert seen == ["task: search result | query: theme"]
    await search("qwen3-embedding:4b")
    assert seen[0] == "Some interview text." and seen[1].endswith("\nQuery:theme")
    await search("nomic-embed-text")
    assert seen == bare


# The name of a model may be written in capitals (models from Hugging Face are).
def test_the_wording_does_not_depend_on_capitals():
    bare = ai._embedding_wording("nomic-embed-text")
    qwen = ai._embedding_wording("qwen3-embedding:8b")
    assert ai._embedding_wording("hf.co/Qwen/Qwen3-Embedding-8B-GGUF:Q8_0") == qwen != bare


# What Ollama says about a refused request reaches the researcher, not an address.
@pytest.mark.asyncio
async def test_ollamas_own_words_are_passed_on(monkeypatch):
    def refuse(request):
        return httpx.Response(400, json={"error": "this model does not support embeddings"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(refuse))
    monkeypatch.setattr(ai, "_get_http_client", lambda: client)
    with pytest.raises(RuntimeError, match="^this model does not support embeddings$"):
        await ai._ollama_embed("text", "qwen3.5:9b", "http://localhost:11434")
    assert ai._ollama_reason(500, "") == "HTTP status 500"
    assert ai._ollama_reason(502, "Bad gateway") == "Bad gateway"


# A long codebook goes without example passages before any code is left out. The answer says
# so only if there were examples.
@pytest.mark.asyncio
@pytest.mark.parametrize("coded", [True, False])
async def test_examples_make_way_before_codes(tmp_path, use_data_dir, monkeypatch, coded):
    passage = "What was said about the plant. " * 4
    project, (doc,) = await _project_with_documents(tmp_path, use_data_dir, [passage])
    for number in range(30):
        code = await codes.create_code(codes.CodeCreate(
            project_id=project["id"], name=f"Code {number}", description="What it means.",
        ))
        if coded:
            await codings.create_coding(codings.CodingCreate(
                document_id=doc["id"], code_id=code["id"], start_pos=0, end_pos=100,
                selected_text=passage[:100],
            ))

    async def generate(prompt, *more, **options):
        return '{"groups": [], "standalone": []}'

    monkeypatch.setattr(ai, "_ollama_generate", generate)
    results = []
    for budget in range(100, 3000, 7):  # from no room at all to more than enough
        monkeypatch.setattr(ai, "_prompt_budget", lambda *parts: budget)
        try:
            result = await ai.suggest_hierarchy(
                ai.HierarchySuggestRequest(project_id=project["id"], llm_model="m")
            )
        except HTTPException:
            continue
        results.append((result["codes_included"], result["examples_included"]))
    if coded:
        assert (30, False) in results and results[-1] == (30, True)
        assert all(number == 30 for number, examples in results if examples)
    else:
        assert (30, True) in results and all(examples for _, examples in results)


# The Consistency Check says how similar a segment is to the OTHER segments of its code, on
# average. The figure for a code does not depend on how many segments it has.
@pytest.mark.asyncio
async def test_a_segment_is_compared_with_the_others_of_its_code(
    tmp_path, use_data_dir, monkeypatch,
):
    passages = ["fits a", "fits b", "fits c", "fits d", "odd one"]
    project, (doc,) = await _project_with_documents(tmp_path, use_data_dir, [". ".join(passages)])
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    text = ". ".join(passages)
    for passage in passages:
        start = text.index(passage)
        await codings.create_coding(codings.CodingCreate(
            document_id=doc["id"], code_id=code["id"], start_pos=start,
            end_pos=start + len(passage), selected_text=passage,
        ))
    seen = []

    async def embed(texts, model, ollama_url):
        seen.extend(texts)
        return [[0.0, 1.0] if text.endswith("odd one") else [1.0, 0.0] for text in texts]

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    result = (await ai.consistency_check(ai.ConsistencyCheckRequest(
        project_id=project["id"], embedding_model="embeddinggemma-2:270m",
    )))["results"][0]
    assert [(o["selected_text"], o["similarity"]) for o in result["outliers"]] == [("odd one", 0.0)]
    assert result["avg_similarity"] == pytest.approx(0.6)  # 6 of the 10 pairs are alike
    assert seen[0] == "title: none | text: fits a"  # the wording of this model, see above


# A document excluded or deleted while a Code Suggest run is under way must not come back
# as a suggestion: Apply would code a document the researcher took out.
@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["excluded", "deleted"])
async def test_suggestions_skip_a_document_taken_out_during_the_run(
    tmp_path, use_data_dir, monkeypatch, change,
):
    project, docs = await _project_with_documents(
        tmp_path, use_data_dir, ["A passage that stays.", "A passage that goes."],
    )
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    seen = []
    record = _recording_embed(seen)

    # The exclusion is saved while Ollama embeds the query, after the documents were listed.
    async def embed(text, model, ollama_url):
        if change == "excluded" and isinstance(text, str):
            await documents.set_ai_exclusions(documents.AiExclusionUpdate(
                project_id=project["id"], excluded_ids=[docs[1]["id"]],
                listed_ids=[doc["id"] for doc in docs],
            ))
        return await record(text, model, ollama_url)

    real_search = ai._search_embeddings

    # The deletion happens after the passages were found, before their text is read.
    def search(*args):
        found = real_search(*args)
        if change == "deleted":
            conn = ai._sync_db()
            conn.execute("DELETE FROM document WHERE id=?", (docs[1]["id"],))
            conn.commit()
            conn.close()
        return found

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    monkeypatch.setattr(ai, "_search_embeddings", search)
    suggestions = await ai.suggest_codings(ai.AutoCodeRequest(
        project_id=project["id"], code_id=code["id"], embedding_model="m",
    ))
    assert [s["document_name"] for s in suggestions] == ["doc-0.txt"]


# The passages that describe a code to Code Suggest come from all of its hand codings, not
# just the first ones, each once, and never from a document excluded from AI.
@pytest.mark.asyncio
async def test_suggestions_draw_on_all_coded_passages(tmp_path, use_data_dir, monkeypatch):
    texts = [" ".join(f"Passage {doc}-{n:02}." for n in range(40)) for doc in "ab"]
    project, docs = await _project_with_documents(tmp_path, use_data_dir, texts)
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    for doc, text in zip(docs, texts):
        for start in range(0, len(text), 14):
            await codings.create_coding(codings.CodingCreate(
                document_id=doc["id"], code_id=code["id"], start_pos=start, end_pos=start + 13,
                selected_text=text[start:start + 13],
            ))
    # A second person coded the first passage too.
    conn = ai._sync_db()
    conn.execute(
        "INSERT INTO coding (document_id, code_id, start_pos, end_pos, selected_text, coder) "
        "VALUES (?, ?, 0, 13, ?, 'Ben')", (docs[0]["id"], code["id"], texts[0][:13]),
    )
    conn.commit()
    conn.close()
    asked = []

    async def embed(text, model, ollama_url):
        if isinstance(text, str):
            asked.append(text)
            return [1.0, 0.0]
        return [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    request = ai.AutoCodeRequest(
        project_id=project["id"], code_id=code["id"], embedding_model="m",
    )
    await ai.suggest_codings(request)
    examples = [line[2:] for line in asked[0].splitlines() if line.startswith("- ")]
    assert len(examples) == len(set(examples)) == ai.SUGGEST_EXAMPLES
    # From the beginning to the end of both documents.
    assert {e[8] for e in examples} == {"a", "b"}
    numbers = sorted(int(e[10:12]) for e in examples)
    assert numbers[0] < 10 and numbers[-1] >= 30
    # A model may read only the beginning of the text: not only the first document's then.
    assert {e[8] for e in examples[:4]} == {"a", "b"}

    await documents.set_ai_exclusions(documents.AiExclusionUpdate(
        project_id=project["id"], excluded_ids=[docs[1]["id"]],
        listed_ids=[doc["id"] for doc in docs],
    ))
    await ai.suggest_codings(request)
    assert "Passage a-" in asked[1] and "Passage b-" not in asked[1]


# One embedding request covers several short documents. When one of them is deleted while
# Ollama works, the passages of the others must still be stored and found.
@pytest.mark.asyncio
async def test_document_deleted_during_embedding_costs_only_its_own_passages(
    tmp_path, use_data_dir, monkeypatch,
):
    project, docs = await _project_with_documents(
        tmp_path, use_data_dir, ["First answer.", "Second answer.", "Third answer."],
    )
    batches = []

    async def embed(text, model, ollama_url):
        if isinstance(text, str):
            return [1.0, 0.0]
        batches.append(len(text))
        await documents.delete_document(docs[1]["id"])
        return [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    request = ai.SimilarSearchRequest(
        project_id=project["id"], query="answer", embedding_model="m", top_k=50,
    )
    found = await ai.find_similar(request)
    assert sorted(r["document_name"] for r in found) == ["doc-0.txt", "doc-2.txt"]
    assert batches == [3]
    await ai.find_similar(request)
    assert batches == [3]  # ... and they were stored, so the next search embeds nothing


# A cancelled search keeps running until Ollama answers its current request. When it then
# stops, it must not switch off or overwrite the progress of a search started after it.
@pytest.mark.asyncio
async def test_cancelled_search_leaves_the_progress_of_the_next_search_alone(
    tmp_path, use_data_dir, monkeypatch,
):
    import asyncio

    project, _ = await _project_with_documents(tmp_path, use_data_dir, ["Some interview text."])
    waiting = [asyncio.Event(), asyncio.Event()]
    release = [asyncio.Event(), asyncio.Event()]
    calls = 0

    # Each search waits inside its embedding request until the test lets it go on.
    async def embed(text, model, ollama_url):
        nonlocal calls
        if isinstance(text, str):
            return [1.0, 0.0]
        number = calls
        calls += 1
        waiting[number].set()
        await release[number].wait()
        return [[1.0, 0.0] for _ in text]

    monkeypatch.setattr(ai, "_ollama_embed", embed)
    request = ai.SimilarSearchRequest(
        project_id=project["id"], query="theme", embedding_model="m",
    )
    first = asyncio.ensure_future(ai.find_similar(request))
    await asyncio.wait_for(waiting[0].wait(), timeout=3)
    await ai.cancel_ai_task()
    second = asyncio.ensure_future(ai.find_similar(request))
    await asyncio.wait_for(waiting[1].wait(), timeout=3)

    release[0].set()
    with pytest.raises(HTTPException) as cancelled:
        await asyncio.wait_for(first, timeout=3)
    assert cancelled.value.status_code == 409
    progress = await ai.embedding_progress()
    assert (progress["active"], progress["current"], progress["total"]) == (True, 1, 1)

    release[1].set()
    assert len(await asyncio.wait_for(second, timeout=3)) == 1
    assert (await ai.embedding_progress())["active"] is False


# Text without sentence marks (some transcripts, scanned pages) has no sentence to snap to;
# a suggestion must then stay a passage instead of growing into the whole document.
def test_snapping_to_sentences_is_limited_in_text_without_sentence_marks():
    from aqda.routers.ai import _snap_to_sentences

    text = ("word " * 2000).strip()
    # A passage of whole words stays as it is; one cut inside words is completed to words.
    assert _snap_to_sentences(text, 5000, 5499) == (5000, 5499)
    assert _snap_to_sentences(text, 5002, 5497) == (5000, 5499)
    # Without spaces there are no words either: the passage is returned unchanged.
    assert _snap_to_sentences("字" * 3000, 1000, 1500) == (1000, 1500)

    # A sentence boundary within reach is still used, on each side separately.
    near = "word " * 400 + "the passage goes on. Next " + "word " * 400
    start = near.index("the passage")
    assert _snap_to_sentences(near, start, start + 11) == (start, near.index("on.") + 3)
    opening = "Start. " + "word " * 400
    assert _snap_to_sentences(opening, 107, 116) == (7, 116)  # the sentence starts 100 back
    assert _snap_to_sentences(opening, 1007, 1016) == (1007, 1016)  # ... 1,000 back


# top_k=-1 once returned all results but the last, and 0 one suggestion.
@pytest.mark.parametrize("top_k", [0, -1])
def test_number_of_results_must_be_at_least_one(top_k):
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        ai.SimilarSearchRequest(project_id=1, query="theme", top_k=top_k)
    with pytest.raises(ValidationError):
        ai.AutoCodeRequest(project_id=1, code_id=1, top_k=top_k)


# httpx gives a read timeout no text; the researcher must still read what happened.
@pytest.mark.asyncio
@pytest.mark.parametrize("silent_on", ["documents", "query", "consistency"])
async def test_embedding_timeout_has_a_readable_message(
    tmp_path, use_data_dir, monkeypatch, silent_on,
):
    import json

    project, docs = await _project_with_documents(tmp_path, use_data_dir, ["One. Two. Three."])
    code = await codes.create_code(codes.CodeCreate(project_id=project["id"], name="Theme"))
    for start, text in [(0, "One."), (5, "Two.")]:
        await codings.create_coding(codings.CodingCreate(
            document_id=docs[0]["id"], code_id=code["id"],
            start_pos=start, end_pos=start + 4, selected_text=text,
        ))

    # Ollama stays silent for the query (one text) or for the passages (a list of texts).
    def handler(request):
        texts = json.loads(request.content)["input"]
        if isinstance(texts, str) == (silent_on == "query"):
            raise httpx.ReadTimeout("")
        return httpx.Response(200, json={"embeddings": [[1.0, 0.0] for _ in texts]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        monkeypatch.setattr(ai, "_get_http_client", lambda: client)
        with pytest.raises(HTTPException) as timed_out:
            if silent_on == "consistency":
                await ai.consistency_check(ai.ConsistencyCheckRequest(
                    project_id=project["id"], embedding_model="m",
                ))
            else:
                await ai.find_similar(ai.SimilarSearchRequest(
                    project_id=project["id"], query="theme", embedding_model="m",
                ))
    assert timed_out.value.status_code == 502
    assert "did not respond" in timed_out.value.detail
    assert not timed_out.value.detail.rstrip().endswith(":")


# "Summarize Theme" in the Codes tab runs beside the AI tab's tools: Cancel in the AI tab
# does not stop it, and each of the two has its own progress display.
@pytest.mark.asyncio
async def test_cancel_in_the_ai_tab_leaves_a_running_summary_alone():
    import time

    summary = ai._begin_cancellable_task(summary=True)
    panel = ai._begin_cancellable_task()
    try:
        await ai.cancel_ai_task()
        ai._check_cancelled(summary)  # goes on
        with pytest.raises(HTTPException):
            ai._check_cancelled(panel)
        assert (ai._group_of(summary), ai._group_of(panel)) == ("summary", "panel")

        ai._generation_progress["summary"].update(
            active=True, phase="writing", words=3, started=time.monotonic()
        )
        assert (await ai.generation_progress("summary"))["phase"] == "writing"
        assert (await ai.generation_progress())["active"] is False
    finally:
        ai._summary_tasks.discard(summary)
        ai._generation_progress["summary"].update(active=False, phase="", words=0)
