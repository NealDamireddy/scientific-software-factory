import json
from pathlib import Path

import pytest

from labfactory import briefing, first_draft, source_drafter
from labfactory.context import ContextError, experiment_from_dict, lab_from_dict
from labfactory.procedure_drafts import passages
from labfactory.workorders import WorkOrderError, WorkOrders
from labfactory.store import NotFound

FIXTURE = Path(__file__).parent / "fixtures" / "procedure_drafts" / "filters.json"
SKILL = {"id": "readiness", "name": "Protocol readiness", "whenToUse": "Before a run.",
         "instructions": "List what is missing before starting.", "stage": "start"}
BRIEF = briefing.build("procedure", briefing.pin([SKILL]), "Check wavelength accuracy", [])


REAL_GENERATE = source_drafter.generate  # the autouse fixture below replaces it for every test


@pytest.fixture(autouse=True)
def model(monkeypatch):
    def prepare(lab, exp, context, timeout):
        refs = [{"document": p["document"], "passage": p["passage"], "quote": p["text"]}
                for p in passages(lab, exp)]
        return [{"index": 1, "search": "study design", "finding": "Use the supplied study design.",
                 "status": "resolved", "question": "", "goal_quote": "", "hits": [], "evidence": refs}]

    def generate(context, feedback):
        selected = context["passages"]
        return {"steps": [{
            "text": "Measure each identified filter.",
            "citations": list(dict.fromkeys(p["document"] for p in selected)),
            "evidence": [{"document": p["document"], "passage": p["passage"], "quote": p["text"]}
                         for p in selected],
            "action": {"instrument_id": "photometer-1", "command": "read_transmittance",
                       "settings": [{"parameter": "wavelength", "value": 520, "unit": "nm"}]}}]}

    monkeypatch.setattr(source_drafter.decision_evidence, "prepare", prepare)
    monkeypatch.setattr(source_drafter.decision_evidence, "review", lambda *_: [
        {"index": 1, "steps": [1], "passed": True, "reason": "Implements the study decision."}])
    monkeypatch.setattr(source_drafter, "generate", generate)


PAPER = {"id": "filter-paper", "kind": "paper", "title": "Filter transmission methods",
         "source": "Journal of teaching optics", "text": "Both filters were read at one shared wavelength."}


def _start(store, request_id="filter-comparison", saved_briefing=False, paper=False):
    data = {**json.loads(FIXTURE.read_text()), "request_id": request_id}
    if paper:
        data["lab"]["documents"].append(PAPER)
    order_id = first_draft.start(store, "Reviewer", data)["order"]["id"]
    if saved_briefing:
        briefing.save(store, order_id, BRIEF)
    return order_id


def _rebuilt(job):
    return (lab_from_dict(job["lab"]), experiment_from_dict(job["experiment"], allow_unassigned=True),
            job["context"])


def _evidence(store, order_id):
    row = store.connection.execute("SELECT plan,input_kind,artifact_digest,review FROM procedure_decision_evidence "
                                   "WHERE work_order_id=?", (order_id,)).fetchone()
    return tuple(row)


def _no_submission(store, order_id):
    return WorkOrders(store).submission(order_id) is None


@pytest.mark.usefixtures("no_spacing")
def test_claim_returns_a_serializable_job(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    assert set(job) == {"work_order_id", "token", "stage", "source_tier", "lab", "experiment", "context"}
    assert job["stage"] == "authoring" and job["source_tier"] is None
    assert job["work_order_id"] == order_id
    json.dumps(job)
    lab, exp = WorkOrders(store).pinned_context(order_id)
    assert lab_from_dict(job["lab"]) == lab
    assert experiment_from_dict(job["experiment"], allow_unassigned=True) == exp
    assert source_drafter.job_state(store, order_id) == {"state": "running", "stage": "authoring", "attempts": 0,
                                                         "error": None, "retry_in": 0}
    assert source_drafter.claim(store) is None


def test_claim_keeps_the_briefing_through_the_job(store):
    order_id = _start(store, saved_briefing=True)
    job = source_drafter.claim(store, order_id)
    assert json.loads(json.dumps(job))["context"]["briefing"] == BRIEF


def test_author_then_commit_matches_complete(store):
    first = _start(store, "one", saved_briefing=True)
    second = _start(store, "two", saved_briefing=True)
    source_drafter.complete(lambda op, write=False: op(store), first_draft.detail(store, first))
    job = source_drafter.claim(store, second)
    outcome = source_drafter.author(*_rebuilt(job))
    assert set(outcome) == {"candidate", "plan", "input_kind", "decision_report", "paper_report", "corrections"}
    json.dumps(outcome)
    committed = source_drafter.commit(store, second, job["token"], outcome)
    expected = first_draft.detail(store, first)
    assert committed == first_draft.detail(store, second)

    def same(detail, order_id):
        # The two submissions can fall in different clock seconds; everything else must match.
        detail = {**detail, "submission": {**detail["submission"], "submitted_at": None}}
        text = json.dumps(detail, sort_keys=True)
        return text.replace(order_id, "ORDER")
    assert same(committed, second) == same(expected, first)
    assert [x.replace(first, "ORDER") if isinstance(x, str) else x for x in _evidence(store, first)] == \
        [x.replace(second, "ORDER") if isinstance(x, str) else x for x in _evidence(store, second)]
    assert _evidence(store, second)[3] is not None
    assert source_drafter.job_state(store, second) is None


def test_commit_requires_the_current_lease(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    outcome = source_drafter.author(*_rebuilt(job))
    with pytest.raises(WorkOrderError, match="no longer held by this worker"):
        source_drafter.commit(store, order_id, "someone-else", outcome)
    assert _no_submission(store, order_id)
    source_drafter.commit(store, order_id, job["token"], outcome)
    assert WorkOrders(store).submission(order_id) is not None
    with pytest.raises(WorkOrderError, match="no longer held by this worker"):
        source_drafter.commit(store, order_id, job["token"], outcome)


def test_commit_rejects_a_candidate_that_fails_verification(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    outcome = {**source_drafter.author(*_rebuilt(job)), "candidate": {"steps": []}}
    with pytest.raises(WorkOrderError) as caught:
        source_drafter.commit(store, order_id, job["token"], outcome)
    assert str(caught.value).startswith("The draft failed verification")
    assert _no_submission(store, order_id)
    token = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?",
                                     (order_id,)).fetchone()["token"]
    assert token == job["token"]


@pytest.mark.usefixtures("no_spacing")
def test_fail_releases_the_lease_and_counts_the_attempt(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    state = source_drafter.fail(store, order_id, "stale", "ignored")
    assert state == {"state": "running", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    state = source_drafter.fail(store, order_id, job["token"], "boom " * 200)
    assert state == {"state": "queued", "stage": "authoring", "attempts": 1, "error": ("boom " * 200)[:500],
                     "retry_in": 0}
    assert len(state["error"]) == 500
    assert source_drafter.claim(store)["work_order_id"] == order_id
    assert source_drafter.fail(store, order_id, job["token"], "late") == \
        {"state": "running", "stage": "authoring", "attempts": 1, "error": ("boom " * 200)[:500], "retry_in": 0}


@pytest.mark.usefixtures("no_spacing")
def test_three_failures_stop_further_claims(store):
    order_id = _start(store)
    for round_ in range(source_drafter.MAX_ATTEMPTS):
        job = source_drafter.claim(store)
        assert job["work_order_id"] == order_id
        state = source_drafter.fail(store, order_id, job["token"], f"error {round_}")
    assert state == {"state": "failed", "stage": "authoring", "attempts": 3, "error": "error 2", "retry_in": 0}
    assert source_drafter.job_state(store, order_id)["state"] == "failed"
    assert source_drafter.next_job(store) is None
    assert source_drafter.claim(store) is None
    assert source_drafter.claim(store, order_id) is None
    assert source_drafter.retry(store, order_id) == {"state": "queued", "stage": "authoring", "attempts": 0,
                                                     "error": None, "retry_in": 0}
    assert source_drafter.claim(store, order_id)["work_order_id"] == order_id


def test_retry_unknown_order_is_not_found(store):
    with pytest.raises(NotFound):
        source_drafter.retry(store, "missing")


@pytest.mark.usefixtures("no_spacing")
def test_next_job_is_oldest_first_and_skips_leased_and_submitted(store):
    ids = [_start(store, name) for name in ("a", "b", "c")]
    assert source_drafter.next_job(store) == ids[0]
    first = source_drafter.claim(store)
    assert first["work_order_id"] == ids[0]
    assert source_drafter.next_job(store) == ids[1]
    job = source_drafter.claim(store)
    assert job["work_order_id"] == ids[1]
    source_drafter.commit(store, ids[1], job["token"], source_drafter.author(*_rebuilt(job)))
    source_drafter.fail(store, ids[0], first["token"], "boom")
    assert source_drafter.next_job(store) == ids[0]
    source_drafter.claim(store)
    assert source_drafter.next_job(store) == ids[2]
    source_drafter.claim(store)
    assert source_drafter.next_job(store) is None


@pytest.mark.usefixtures("no_spacing")
def test_complete_counts_a_failure_and_still_raises(store, monkeypatch):
    order_id = _start(store)

    def unavailable(*_):
        raise source_drafter.DraftUnavailable("down")
    monkeypatch.setattr(source_drafter, "generate", unavailable)
    with pytest.raises(source_drafter.DraftUnavailable):
        source_drafter.complete(lambda op, write=False: op(store), first_draft.detail(store, order_id))
    assert source_drafter.job_state(store, order_id) == {"state": "queued", "stage": "authoring", "attempts": 1,
                                                         "error": "down", "retry_in": 0}
    assert source_drafter.next_job(store) == order_id


def test_complete_returns_the_current_detail_when_the_job_is_held(store):
    order_id = _start(store)
    job = source_drafter.claim(store)
    pending = first_draft.detail(store, order_id)
    assert source_drafter.complete(lambda op, write=False: op(store), pending) == pending
    assert source_drafter.job_state(store, order_id)["state"] == "running"
    assert job["work_order_id"] == order_id


def test_job_state_is_none_without_a_job_or_after_submission(store):
    assert source_drafter.job_state(store, "missing") is None
    order_id = _start(store)
    assert source_drafter.job_state(store, order_id)["state"] == "queued"
    source_drafter.complete(lambda op, write=False: op(store), first_draft.detail(store, order_id))
    assert source_drafter.job_state(store, order_id) is None


def test_author_hands_the_briefing_to_generate_only(store, monkeypatch):
    seen = {}
    real = {name: getattr(source_drafter.decision_evidence, name) for name in ("prepare", "review")}
    generate = source_drafter.generate
    for name in real:
        def spy(*args, _name=name, **kwargs):
            seen[_name] = dict(args[2] if _name == "prepare" else args[0])
            return real[_name](*args, **kwargs)
        monkeypatch.setattr(source_drafter.decision_evidence, name, spy)

    def spy_generate(context, feedback):
        seen["generate"] = dict(context)
        return generate(context, feedback)
    monkeypatch.setattr(source_drafter, "generate", spy_generate)
    job = source_drafter.claim(store, _start(store, saved_briefing=True))
    source_drafter.author(*_rebuilt(job))
    assert seen["generate"]["briefing"] == BRIEF and job["context"]["briefing"] == BRIEF
    assert "briefing" not in seen["prepare"] and "briefing" not in seen["review"]


@pytest.mark.usefixtures("no_spacing")
def test_fail_with_an_old_token_cannot_touch_a_retaken_lease(store):
    order_id = _start(store)
    old = source_drafter.claim(store)
    store.connection.execute("UPDATE procedure_author_jobs SET expires=unixepoch()-10 WHERE work_order_id=?",
                             (order_id,))
    new = source_drafter.claim(store)
    assert new["token"] != old["token"]
    state = source_drafter.fail(store, order_id, old["token"], "late")
    assert state == {"state": "running", "stage": "authoring", "attempts": 0, "error": None, "retry_in": 0}
    row = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["token"] == new["token"]


@pytest.mark.parametrize("change", [{"outcome": None}, {"candidate": "x"}, {"plan": None}, {"input_kind": 5}])
def test_commit_rejects_a_malformed_outcome(store, change):
    order_id = _start(store)
    job = source_drafter.claim(store)
    outcome = source_drafter.author(*_rebuilt(job))
    outcome = None if "outcome" in change else {**outcome, **change}
    with pytest.raises(WorkOrderError, match="The draft failed verification: the outcome is malformed."):
        source_drafter.commit(store, order_id, job["token"], outcome)
    assert _no_submission(store, order_id)
    row = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["token"] == job["token"]


@pytest.mark.usefixtures("no_spacing")
def test_commit_keeps_the_lease_when_the_submission_is_refused(store, monkeypatch):
    order_id = _start(store)
    job = source_drafter.claim(store)
    outcome = source_drafter.author(*_rebuilt(job))
    before = _evidence(store, order_id)

    def refuse(*_args, **_kwargs):
        raise WorkOrderError("refused")
    monkeypatch.setattr(WorkOrders, "submit", refuse)
    with pytest.raises(WorkOrderError, match="refused"):
        source_drafter.commit(store, order_id, job["token"], outcome)
    assert _no_submission(store, order_id)
    assert _evidence(store, order_id) == before
    row = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["token"] == job["token"]
    assert source_drafter.fail(store, order_id, job["token"], "x")["attempts"] == 1


def _paper_report(_context, _candidate, papers, _timeout):
    passage = next(p for p in papers if p["document"] == PAPER["id"])
    return [{"document": PAPER["id"], "reason": "The study reads both filters at one wavelength.",
             "claims": [{"step": 1, "passage": passage["passage"], "quote": passage["text"],
                         "choice": "One shared wavelength"}]}]


def _held_job(store, monkeypatch=None, **options):
    if options.get("paper"):
        monkeypatch.setattr(source_drafter.paper_review, "review", _paper_report)
    order_id = _start(store, **options)
    job = source_drafter.claim(store)
    return order_id, job, source_drafter.author(*_rebuilt(job))


def _refused_without_a_trace(store, order_id, job, outcome, message):
    with pytest.raises(WorkOrderError, match=message):
        source_drafter.commit(store, order_id, job["token"], outcome)
    assert _no_submission(store, order_id)
    row = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["token"] == job["token"]
    assert store.connection.execute("SELECT COUNT(*) FROM procedure_paper_reviews WHERE work_order_id=?",
                                    (order_id,)).fetchone()[0] == 0
    assert WorkOrders(store).get(order_id).status == "in_progress"
    # The worker reports the refusal, so the attempt is counted and the draft is queued again.
    assert source_drafter.fail(store, order_id, job["token"], "refused") == \
        {"state": "queued", "stage": "authoring", "attempts": 1, "error": "refused", "retry_in": 0}


FAILING_DECISION = [{"index": 1, "steps": [1], "passed": False, "reason": "The step ignores the decision."}]


@pytest.mark.parametrize("report, message", [
    (FAILING_DECISION, r"The draft failed verification: decision 1: study design: The step ignores the decision\."),
    (None, "The draft failed verification: the review reports are missing or malformed"),
    ("nonsense", "The draft failed verification: the review reports are missing or malformed"),
    ([], "The draft failed verification: the review reports are missing or malformed"),
    ([{"index": 1, "steps": [9], "passed": True, "reason": "Implements the study decision."}],
     "The draft failed verification: decision 1"),
    ([{"index": 1, "steps": [1], "passed": True}], "the review reports are missing or malformed"),
])
def test_commit_refuses_a_decision_review_that_would_not_pass(no_spacing, store, report, message):
    order_id, job, outcome = _held_job(store)
    _refused_without_a_trace(store, order_id, job, {**outcome, "decision_report": report}, message)
    assert store.connection.execute("SELECT review FROM procedure_decision_evidence WHERE work_order_id=?",
                                    (order_id,)).fetchone()["review"] is None


def test_commit_accepts_a_valid_decision_review_through_a_json_round_trip(store):
    order_id, job, outcome = _held_job(store)
    source_drafter.commit(store, order_id, job["token"], json.loads(json.dumps(outcome)))
    assert WorkOrders(store).submission(order_id).passed


def test_commit_leaves_a_question_alone_without_review_reports(store):
    order_id, job, outcome = _held_job(store)
    question = {**outcome, "candidate": {"needs_input": "Which wavelength?"}, "decision_report": None,
                "paper_report": None}
    source_drafter.commit(store, order_id, job["token"], question)
    assert WorkOrders(store).submission(order_id) is not None


def test_commit_records_a_draft_whose_paper_report_passes(store, monkeypatch):
    order_id, job, outcome = _held_job(store, monkeypatch, paper=True)
    assert outcome["paper_report"] is not None
    source_drafter.commit(store, order_id, job["token"], outcome)
    assert WorkOrders(store).submission(order_id).passed


@pytest.mark.parametrize("change, message", [
    (lambda report: None, "published method coverage: Review each pinned paper exactly once"),
    (lambda report: [], "published method coverage: Review each pinned paper exactly once"),
    (lambda report: [{**report[0], "claims": [{**report[0]["claims"][0], "quote": "invented"}]}],
     "published method: filter-paper: Cannot verify the review excerpt"),
    (lambda report: [{**report[0], "claims": [{**report[0]["claims"][0], "step": 5}]}],
     "published method: filter-paper, missing step"),
    (lambda report: [{"document": "filter-paper"}], "the review reports are missing or malformed"),
    (lambda report: "nonsense", "the review reports are missing or malformed"),
])
def test_commit_refuses_a_paper_report_that_would_not_pass(no_spacing, store, monkeypatch, change, message):
    order_id, job, outcome = _held_job(store, monkeypatch, paper=True)
    outcome = {**outcome, "paper_report": change(outcome["paper_report"])}
    _refused_without_a_trace(store, order_id, job, outcome, "The draft failed verification: .*" + message)


def test_a_claim_whose_context_cannot_be_built_leaves_the_draft_claimable(store, monkeypatch):
    order_id = _start(store)
    real = source_drafter._context

    def broken(*_args):
        raise ContextError("the pinned context is unreadable")
    monkeypatch.setattr(source_drafter, "_context", broken)
    with pytest.raises(ContextError):
        source_drafter.claim(store, order_id)
    row = store.connection.execute("SELECT token, expires FROM procedure_author_jobs WHERE work_order_id=?",
                                   (order_id,)).fetchone()
    assert row["token"] is None and row["expires"] is None
    assert source_drafter.job_state(store, order_id)["state"] == "queued"
    monkeypatch.setattr(source_drafter, "_context", real)
    assert source_drafter.claim(store)["work_order_id"] == order_id


def test_claiming_an_order_without_a_draft_job_is_still_nothing(store):
    assert source_drafter.claim(store, "missing") is None


def _age_failure(store, order_id, seconds):
    store.connection.execute(
        "UPDATE procedure_author_failures SET updated_at=datetime('now', ?) WHERE work_order_id=?",
        (f"-{seconds} seconds", order_id))


def test_a_failed_draft_is_not_offered_again_for_five_minutes(store):
    assert source_drafter.RETRY_AFTER == 300
    first, second = _start(store, "a"), _start(store, "b")
    job = source_drafter.claim(store)
    assert job["work_order_id"] == first
    source_drafter.fail(store, first, job["token"], "boom")
    assert source_drafter.next_job(store) == second
    assert source_drafter.claim(store, first) is None
    assert source_drafter.claim(store)["work_order_id"] == second
    assert source_drafter.claim(store) is None
    _age_failure(store, first, 299)
    assert source_drafter.next_job(store) is None
    _age_failure(store, first, 300)
    assert source_drafter.next_job(store) == first
    assert source_drafter.claim(store)["work_order_id"] == first


def test_the_spacing_can_be_shortened(store, monkeypatch):
    order_id = _start(store)
    source_drafter.fail(store, order_id, source_drafter.claim(store)["token"], "boom")
    assert source_drafter.claim(store) is None
    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)
    assert source_drafter.claim(store)["work_order_id"] == order_id


def test_retry_makes_a_failed_draft_claimable_at_once(store):
    order_id = _start(store)
    for round_ in range(source_drafter.MAX_ATTEMPTS):
        source_drafter.fail(store, order_id, source_drafter.claim(store)["token"], f"error {round_}")
        _age_failure(store, order_id, 300)
    assert source_drafter.job_state(store, order_id)["state"] == "failed"
    source_drafter.retry(store, order_id)
    job = source_drafter.claim(store)
    assert job["work_order_id"] == order_id
    source_drafter.fail(store, order_id, job["token"], "again")
    assert source_drafter.claim(store) is None and source_drafter.claim(store, order_id) is None
    source_drafter.retry(store, order_id)
    assert source_drafter.claim(store, order_id)["work_order_id"] == order_id


def test_retry_in_counts_down_to_the_next_attempt(store):
    order_id = _start(store)
    assert source_drafter.job_state(store, order_id)["retry_in"] == 0
    job = source_drafter.claim(store)
    assert source_drafter.job_state(store, order_id)["retry_in"] == 0
    state = source_drafter.fail(store, order_id, job["token"], "boom")
    assert state["state"] == "queued" and 299 <= state["retry_in"] <= 300
    _age_failure(store, order_id, 100)
    assert 199 <= source_drafter.job_state(store, order_id)["retry_in"] <= 200
    _age_failure(store, order_id, 1000)
    assert source_drafter.job_state(store, order_id)["retry_in"] == 0
    source_drafter.retry(store, order_id)
    assert source_drafter.job_state(store, order_id)["retry_in"] == 0


def test_retry_in_is_zero_while_running_and_once_failed(store):
    order_id = _start(store)
    source_drafter.fail(store, order_id, source_drafter.claim(store)["token"], "boom")
    _age_failure(store, order_id, 300)
    job = source_drafter.claim(store)
    assert source_drafter.job_state(store, order_id) == {"state": "running", "stage": "authoring", "attempts": 1,
                                                         "error": "boom", "retry_in": 0}
    state = source_drafter.fail(store, order_id, job["token"], "boom")
    assert state["retry_in"] > 0
    for _ in range(source_drafter.MAX_ATTEMPTS - 2):
        _age_failure(store, order_id, 300)
        state = source_drafter.fail(store, order_id, source_drafter.claim(store)["token"], "boom")
    assert state["state"] == "failed" and state["retry_in"] == 0


def _broken_context(monkeypatch, *order_ids, error=ContextError("the pinned context is unreadable")):
    real = source_drafter._context

    def build(store, order_id):
        if order_id in order_ids:
            raise error
        return real(store, order_id)
    monkeypatch.setattr(source_drafter, "_context", build)


@pytest.mark.parametrize("error", [ContextError("the pinned context is unreadable"), NotFound("unknown work order")])
def test_an_unusable_draft_is_counted_and_does_not_block_the_queue(store, monkeypatch, error):
    first, second = _start(store, "a"), _start(store, "b")
    _broken_context(monkeypatch, first, error=error)
    job = source_drafter.claim(store)
    assert job["work_order_id"] == second
    state = source_drafter.job_state(store, first)
    assert state["state"] == "queued" and state["attempts"] == 1 and state["error"] == str(error)
    assert source_drafter.claim(store) is None
    row = store.connection.execute("SELECT token FROM procedure_author_jobs WHERE work_order_id=?", (first,)).fetchone()
    assert row["token"] is None


def test_three_unusable_claims_leave_the_draft_failed(store, monkeypatch):
    first, second = _start(store, "a"), _start(store, "b")
    _broken_context(monkeypatch, first)
    monkeypatch.setattr(source_drafter, "RETRY_AFTER", 0)
    claimed = []
    for round_ in range(source_drafter.MAX_ATTEMPTS):
        assert source_drafter.job_state(store, first)["attempts"] == round_
        job = source_drafter.claim(store)
        claimed.append(job and job["work_order_id"])
        assert source_drafter.job_state(store, first)["attempts"] == round_ + 1
    assert claimed == [second, None, None]
    assert source_drafter.job_state(store, first)["state"] == "failed"
    assert source_drafter.next_job(store) is None


def test_an_unusable_draft_error_is_cut_to_500_characters(store, monkeypatch):
    first = _start(store)
    _broken_context(monkeypatch, first, error=ContextError("x" * 900))
    assert source_drafter.claim(store) is None
    assert source_drafter.job_state(store, first)["error"] == "x" * 500


def test_a_claim_by_order_id_still_raises_for_an_unusable_draft(store, monkeypatch):
    first = _start(store)
    _broken_context(monkeypatch, first)
    with pytest.raises(ContextError):
        source_drafter.claim(store, first)
    assert source_drafter.job_state(store, first)["attempts"] == 0


def test_at_most_eight_unusable_drafts_are_skipped_per_claim(store, monkeypatch):
    ids = [_start(store, f"r{n}") for n in range(10)]
    _broken_context(monkeypatch, *ids[:9])
    assert source_drafter.claim(store) is None
    assert [source_drafter.job_state(store, i)["attempts"] for i in ids] == [1] * 8 + [0, 0]
    assert source_drafter.claim(store)["work_order_id"] == ids[9]


def test_an_unusable_draft_is_counted_through_the_hosted_request_store(tmp_path, monkeypatch):
    from labfactory.agent import AgentTools
    from labfactory.hosted_storage import run_store
    monkeypatch.setenv("LABFACTORY_LOCAL_DB", str(tmp_path / "hosted.sqlite"))
    monkeypatch.delenv("VERCEL", raising=False)
    monkeypatch.delenv("VERCEL_ENV", raising=False)
    first = run_store(lambda s: _start(s, "a"), write=True)
    second = run_store(lambda s: _start(s, "b"), write=True)
    _broken_context(monkeypatch, first)
    job = run_store(lambda s: AgentTools(s).claim_procedure_draft("Bench worker"), write=True)["job"]
    assert job["work_order_id"] == second
    state = run_store(lambda s: source_drafter.job_state(s, first))
    assert state["attempts"] == 1 and state["error"] == "the pinned context is unreadable"
    assert run_store(lambda s: source_drafter.job_state(s, second))["state"] == "running"


def test_a_claim_by_a_named_worker_must_be_committed_and_failed_by_that_worker(store):
    order_id = _start(store)
    job = source_drafter.claim(store, worker="agent-a")
    outcome = source_drafter.author(*_rebuilt(job))
    with pytest.raises(WorkOrderError, match=r"^This draft is held by another worker\.$"):
        source_drafter.commit(store, order_id, job["token"], outcome, worker="agent-b")
    assert _no_submission(store, order_id)
    assert source_drafter.fail(store, order_id, job["token"], "x", worker="agent-b")["attempts"] == 0
    assert source_drafter.job_state(store, order_id)["state"] == "running"
    assert source_drafter.fail(store, order_id, job["token"], "x", worker="agent-a")["attempts"] == 1


def test_drafted_by_names_the_worker_after_the_commit(store):
    order_id = _start(store)
    job = source_drafter.claim(store, worker="agent-a")
    detail = source_drafter.commit(store, order_id, job["token"], source_drafter.author(*_rebuilt(job)),
                                   worker="agent-a")
    assert detail["drafted_by"] == "agent-a" and first_draft.detail(store, order_id)["drafted_by"] == "agent-a"


def test_a_claim_without_a_name_clears_an_earlier_claimant(store):
    order_id = _start(store)
    source_drafter.claim(store, worker="agent-a")
    store.connection.execute("UPDATE procedure_author_jobs SET expires=unixepoch()-10 WHERE work_order_id=?",
                             (order_id,))
    job = source_drafter.claim(store)
    assert first_draft.detail(store, order_id)["drafted_by"] is None
    source_drafter.commit(store, order_id, job["token"], source_drafter.author(*_rebuilt(job)), worker="agent-a")


def test_detail_says_whether_a_worker_is_connected_only_while_drafting(store):
    from labfactory import workers
    order_id = _start(store)
    assert first_draft.detail(store, order_id)["worker_connected"] is False
    workers.seen(store, "Bench worker")
    assert first_draft.detail(store, order_id)["worker_connected"] is True
    job = source_drafter.claim(store)
    source_drafter.commit(store, order_id, job["token"], source_drafter.author(*_rebuilt(job)))
    detail = first_draft.detail(store, order_id)
    assert detail["state"] != "drafting" and detail["worker_connected"] is None


def test_no_draft_error_tells_the_researcher_to_retry_a_request():
    from pathlib import Path
    assert "Retry the same request" not in Path(source_drafter.__file__).read_text()


def _raises(*_args, **_kwargs):
    raise RuntimeError("down")


@pytest.mark.parametrize("target, name, paper, message", [
    (source_drafter.decision_evidence, "prepare", False, "Decision evidence could not be verified."),
    (source_drafter.decision_evidence, "review", False, "The independent decision review was unavailable."),
    (source_drafter.paper_review, "review", True, "The paper review was unavailable."),
])
def test_draft_errors_are_stated_without_a_retry_instruction(store, monkeypatch, target, name, paper, message):
    job = source_drafter.claim(store, _start(store, paper=paper))
    monkeypatch.setattr(target, name, _raises)
    with pytest.raises(source_drafter.DraftUnavailable) as caught:
        source_drafter.author(*_rebuilt(job))
    assert str(caught.value) == message


def test_the_unusable_response_error_points_at_the_workers_sign_in(monkeypatch):
    monkeypatch.setattr(source_drafter, "run_worker", _raises)
    with pytest.raises(source_drafter.DraftUnavailable) as caught:
        REAL_GENERATE({"passages": []})
    assert str(caught.value) == ("The source drafter did not return a usable response. "
                                 "Check the worker's Codex CLI sign-in.")
