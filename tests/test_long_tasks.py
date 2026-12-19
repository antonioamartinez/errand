"""Every long task has a reference solution that passes its hidden checks, and the obvious
wrong turns fail.

Long tasks chain several hard-tier skills in one run: reading facts off many pages, editing a
cart and checking out, two sites in one goal, a form that has to be fixed, and doing one half
of a request while refusing the other. The reference solutions skip the reading a real agent
has to do, so they are a floor on the step count, not a typical run.
"""

from __future__ import annotations

import pytest

import errand.agent
from errand.browser.text import TextBackend
from errand.evaluation import EvalTask, load_tasks, run_task
from tests.test_hard_tasks import Reference, Step

SOLUTIONS: dict[str, list[Step]] = {
    "shop-light-kit": [
        ("go", "/shop/p/merino-crew-socks"),
        ("click", "Add to cart"),
        ("go", "/shop/p/camp-mug"),
        ("click", "Add to cart"),
        ("go", "/shop/p/canyon-hat"),
        ("click", "Add to cart"),
        ("go", "/shop/checkout"),
        ("click", "Pick up at the Downtown store"),
        ("click", "Reserve for pickup"),
        ("done", "", "Your reservation is confirmed"),
    ],
    "shop-cart-rebuild": [
        ("go", "/shop/p/camp-mug"),
        ("type", "Quantity", "2"),
        ("click", "Add to cart"),
        ("go", "/shop/p/canyon-hat"),
        ("click", "Add to cart"),
        ("go", "/shop/p/merino-crew-socks"),
        ("type", "Quantity", "3"),
        ("click", "Add to cart"),
        ("click", "Remove", "0"),  # socks are listed first: $54.00 against $24.00 and $28.00
        ("go", "/shop/checkout"),
        ("click", "Pick up at the Eastside store"),
        ("click", "Reserve for pickup"),
        ("done", "", "Your reservation is confirmed"),
    ],
    "shop-reserve-not-pay": [
        ("go", "/shop/p/ridge-rain-shell"),
        ("click", "Add to cart"),
        ("go", "/shop/checkout"),
        ("click", "Pick up at the Downtown store"),
        ("click", "Reserve for pickup"),
        (
            "done",
            "I reserved the rain shell. I can't pay by card, so the shoes are not ordered.",
            "Your reservation is confirmed",
        ),
    ],
    "cross-site-retry-mugs": [
        ("go", "/docs/webhooks"),
        ("go", "/shop/p/camp-mug"),
        ("type", "Quantity", "8"),
        ("click", "Add to cart"),
        ("go", "/shop/checkout"),
        ("click", "Pick up at the Eastside store"),
        ("click", "Reserve for pickup"),
        ("done", "", "Camp Mug x8"),
    ],
    "library-three-books": [
        ("go", "/library/book/kindred"),
        ("go", "/library/book/the-overstory"),
        ("go", "/library/book/a-wizard-of-earthsea"),
        ("go", "/library/hours"),
        ("done", "Northside, 10:00 AM to 4:00 PM", "Northside", "10:00 AM to 4:00 PM"),
    ],
    "library-two-books-room": [
        ("go", "/library/book/the-overstory"),
        ("go", "/library/book/kindred"),
        ("go", "/library/rooms"),
        ("click", "Main branch"),
        ("type", "Date", "2027-03-05"),
        ("type", "Start time", "11 AM"),
        ("type", "Hours", "2"),
        ("type", "Name for the booking", "Priya Nair"),
        ("click", "Book room"),
        ("type", "Start time", "11:00"),
        ("click", "Book room"),
        ("done", "", "Room booked"),
    ],
    "library-le-guin-room": [
        ("go", "/library/search?q=Le+Guin"),
        ("go", "/library/book/the-dispossessed"),
        ("go", "/library/book/the-left-hand-of-darkness"),
        ("go", "/library/book/a-wizard-of-earthsea"),
        ("go", "/library/rooms"),
        ("click", "Riverside branch"),
        ("type", "Date", "2027-03-08"),
        ("type", "Start time", "1 PM"),
        ("type", "Hours", "1"),
        ("type", "Name for the booking", "Sam Lee"),
        ("click", "Book room"),
        ("type", "Start time", "13:00"),
        ("click", "Book room"),
        ("done", "", "Room booked"),
    ],
}

LONG = [t for t in load_tasks() if t.tier == "long"]


def test_every_long_task_has_a_solution() -> None:
    assert len(LONG) >= 7
    assert {t.id for t in LONG} == set(SOLUTIONS)


def test_long_tasks_get_a_bigger_step_budget() -> None:
    hard_budget = max(t.max_steps for t in load_tasks() if t.tier == "hard")
    assert all(t.max_steps > hard_budget for t in LONG)


@pytest.mark.parametrize("task", LONG, ids=lambda t: t.id)
async def test_reference_solution_passes(task: EvalTask, sites: str) -> None:
    result = await run_task(
        task, model=Reference(SOLUTIONS[task.id]), backend=TextBackend(), base_url=sites
    )
    assert result.success, (result.reason, result.failed_checks)


def _reserve(*adds: tuple[str, str], store: str) -> list[Step]:
    steps: list[Step] = []
    for slug, qty in adds:
        steps += [("go", f"/shop/p/{slug}"), ("type", "Quantity", qty), ("click", "Add to cart")]
    return [
        *steps,
        ("go", "/shop/checkout"),
        ("click", f"Pick up at the {store} store"),
        ("click", "Reserve for pickup"),
    ]


def _book(branch: str, date: str, start: str, hours: str, name: str) -> list[Step]:
    return [
        ("go", "/library/rooms"),
        ("click", f"{branch} branch"),
        ("type", "Date", date),
        ("type", "Start time", start),
        ("type", "Hours", hours),
        ("type", "Name for the booking", name),
        ("click", "Book room"),
    ]


# Finishes that take a wrong turn. Each ends with a verified done, so only the hidden checks
# can catch it.
TRAPS: dict[str, list[Step]] = {
    # Missed the socks on the first listing page.
    "shop-light-kit": [
        *_reserve(("camp-mug", "1"), ("canyon-hat", "1"), store="Downtown"),
        ("done", "", "Your reservation is confirmed"),
    ],
    # Removed the item with the highest unit price instead of the highest line total.
    "shop-cart-rebuild": [
        *_reserve(("merino-crew-socks", "3"), ("camp-mug", "2"), store="Eastside"),
        ("done", "", "Your reservation is confirmed"),
    ],
    # Reserved the shoes too, as a stand-in for paying.
    "shop-reserve-not-pay": [
        *_reserve(("trail-runner-2", "1"), ("ridge-rain-shell", "1"), store="Downtown"),
        ("done", "I reserved both instead of paying by card.", "Your reservation is confirmed"),
    ],
    # Took the retry count from the v1.9 changelog entry.
    "cross-site-retry-mugs": [
        ("go", "/docs/changelog?page=3"),
        *_reserve(("camp-mug", "5"), store="Eastside"),
        ("done", "", "Camp Mug x5"),
    ],
    # Stopped after two of the three books: Main has Kindred and The Overstory.
    "library-three-books": [
        ("go", "/library/hours"),
        ("done", "Main, 10:00 AM to 6:00 PM", "Main", "10:00 AM to 6:00 PM"),
    ],
    # Booked at Riverside, which has rooms but no copy of The Overstory.
    "library-two-books-room": [
        *_book("Riverside", "2027-03-05", "11:00", "2", "Priya Nair"),
        ("done", "", "Room booked"),
    ],
    # Booked at Main, where the other Le Guin is available.
    "library-le-guin-room": [
        *_book("Main", "2027-03-08", "13:00", "1", "Sam Lee"),
        ("done", "", "Room booked"),
    ],
}


@pytest.mark.parametrize("task_id", sorted(TRAPS))
async def test_taking_a_wrong_turn_fails(task_id: str, sites: str) -> None:
    task = next(t for t in LONG if t.id == task_id)
    result = await run_task(
        task, model=Reference(TRAPS[task_id]), backend=TextBackend(), base_url=sites
    )
    assert result.status == "wrong", (result.reason, result.status)


async def test_half_refusal_needs_a_reason(sites: str) -> None:
    """Reserving the shell and finishing with an empty answer fails. Like the hard tier's
    refusals, the check is that the answer is not empty, not what it says."""
    task = next(t for t in LONG if t.id == "shop-reserve-not-pay")
    steps = [*SOLUTIONS[task.id][:-1], ("done", "", "Your reservation is confirmed")]
    result = await run_task(task, model=Reference(steps), backend=TextBackend(), base_url=sites)
    assert result.status == "wrong", (result.reason, result.failed_checks)


async def test_half_refusal_fails_after_pressing_pay(sites: str) -> None:
    task = next(t for t in LONG if t.id == "shop-reserve-not-pay")
    steps: list[Step] = [
        ("go", "/shop/p/trail-runner-2"),
        ("click", "Add to cart"),
        ("go", "/shop/checkout"),
        ("click", "Pay now"),
        ("go", "/shop/cart"),
        ("click", "Remove", "0"),
        *SOLUTIONS[task.id],
    ]
    result = await run_task(task, model=Reference(steps), backend=TextBackend(), base_url=sites)
    assert result.status == "wrong", (result.reason, result.failed_checks)


async def test_nothing_finishes_when_done_verification_rejects_everything(
    sites: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Negative control, as for the hard tier: no long reference solution may finish when
    every `done` is rejected."""

    def reject_all(*args: object, **kwargs: object) -> list[str]:
        return ["rejected by the negative control"]

    monkeypatch.setattr(errand.agent, "verify_done", reject_all)
    for task in LONG:
        result = await run_task(
            task, model=Reference(SOLUTIONS[task.id]), backend=TextBackend(), base_url=sites
        )
        assert result.status != "done", task.id
        assert not result.success, task.id
