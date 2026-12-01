"""Test helper: complete queued procedure drafts the way a worker would, without a model server."""

from labfactory import first_draft, source_drafter


def finish_drafts(run_store=None, raise_errors=False):
    """Complete every claimable draft in turn and return the order ids that left "drafting".

    A completion that raises leaves its draft failed once (still "drafting"); the exception is
    re-raised only with raise_errors=True. An order that comes up a second time stops the loop.
    """
    if run_store is None:
        from labfactory.hosted_storage import run_store
    seen, done = set(), []
    while (order_id := run_store(source_drafter.next_job)) is not None and order_id not in seen:
        seen.add(order_id)
        pending = run_store(lambda store: first_draft.detail(store, order_id))
        try:
            result = source_drafter.complete(run_store, pending)
        except Exception:
            if raise_errors:
                raise
            continue
        if result["state"] != "drafting":
            done.append(order_id)
    return done
