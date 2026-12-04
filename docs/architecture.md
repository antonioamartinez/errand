# Architecture

errand has one loop and two seams. The loop in `agent.py` observes a page, asks a model for one
action, checks that action, executes it and decides whether to stop. Models plug in through the
`Model` protocol (`models/base.py`) and browsers through the `Browser` and `Backend` protocols
(`browser/base.py`). Everything the loop accepts or rejects is decided by code that does not
depend on which model or browser is behind those seams: `browser/guard.py` for actions and
`checks.py` for a claimed finish.

The evaluation harness wraps the same loop. It serves the bundled sites, runs each task with a
fresh model and a fresh browser session, and then scores the finished run against checks the
model never saw.

```mermaid
flowchart TB
    CLI["cli.py<br/>errand run | eval | replay | serve-sites"]
    EVAL["evaluation.py<br/>run_eval, run_task, Report"]
    TASKS[("data/tasks.jsonl<br/>EvalTask: goal, start, hidden checks, tier")]
    SITES["sites/server.py serve_sites<br/>sites/pages.py, 127.0.0.1 only"]
    REPLAY["replay.py<br/>replay"]
    TRACE[("trace.py<br/>TraceWriter, JSONL trace")]

    subgraph LOOP["agent.py"]
        AGENT["run_agent<br/>AgentConfig, LoopDetector"]
    end

    subgraph MODELS["models/"]
        PROTO_M["Model protocol<br/>DecisionContext -> Decision"]
        HEUR["HeuristicModel"]
        SCRIPT["ScriptedModel"]
        CLAUDE["ClaudeModel<br/>prompt.py: SYSTEM_PROMPT, TOOLS"]
    end

    ACTIONS["actions.py<br/>Action: Click | Type | Navigate | Scroll | Done"]
    GUARD["browser/guard.py<br/>check, check_origin"]
    CHECKS["checks.py<br/>verify_done, passes"]

    subgraph BROWSERS["browser/"]
        PROTO_B["Browser / Backend protocols"]
        PW["playwright.py<br/>PlaywrightBackend, PlaywrightPage"]
        TEXT["text.py<br/>TextBackend, TextBrowser"]
    end

    OBS["observation.py<br/>Observation, Element, fingerprint"]
    API(["Anthropic API"])

    CLI --> EVAL
    CLI --> AGENT
    CLI --> REPLAY
    CLI --> SITES
    EVAL --> TASKS
    EVAL --> AGENT
    EVAL -- "score final page and answer" --> CHECKS
    REPLAY -- "recorded actions" --> SCRIPT
    REPLAY --> AGENT
    REPLAY -- "compare fingerprints" --> TRACE
    AGENT -- "goal, page, history, notes" --> PROTO_M
    PROTO_M --> HEUR
    PROTO_M --> SCRIPT
    PROTO_M --> CLAUDE
    CLAUDE --> API
    PROTO_M -- "one Action" --> ACTIONS
    ACTIONS --> AGENT
    AGENT -- "click, type, navigate, scroll" --> GUARD
    AGENT -- "done" --> CHECKS
    GUARD -- "checked action" --> PROTO_B
    PROTO_B --> PW
    PROTO_B --> TEXT
    PW -- "HTTP" --> SITES
    TEXT -- "HTTP" --> SITES
    PW --> OBS
    TEXT --> OBS
    OBS --> AGENT
    AGENT --> TRACE
```

A step goes like this. `run_agent` builds a `DecisionContext` from the goal, the current
`Observation`, the last few `StepRecord`s and the notes the model has kept, and the model
returns a `Decision` holding one `Action`. `LoopDetector` counts the pair of page fingerprint
and action signature. A `Done` goes to `verify_done`; any other action goes through
`guard.check` and then `Browser.execute`, after which the browser produces a fresh
`Observation`. When a trace is requested, `TraceWriter` records each step with the rendered
observation and its fingerprint, which is what `replay` later compares against.

## Decisions

These record choices already in the code.

### 1. The model sees a reduced page, built the same way by both backends

Context. Raw HTML is large, varies between a real browser and a parser, and gives the model
selectors that may not mean the element it was shown. The tests and the eval also need to run
without installing Chromium.

Decision. Both backends reduce a page to an `Observation`: numbered interactive elements with
role, accessible name, value, checked, disabled and sensitive flags, plus normalized visible
text. Chromium computes it with one injected script and tags each element with
`data-errand-ref`, so actions target exactly what the model saw. `TextBackend` builds the same
structure with httpx and `html.parser`.

Consequences. Prompts stay small, refs are unambiguous, and the backends can be held to parity:
a Chromium test asserts that the baseline's eval results match the text backend task for task
and step for step. The price is coverage of real pages. The snapshot does not enter iframes or
shadow roots, and the text backend runs no JavaScript, so the bundled sites are server-rendered.

### 2. One guard in front of every browser, and a second layer inside Chromium

Context. Safety limits that live inside a backend drift between backends and are easy to skip
when a new backend is added. A model can also be talked into leaving the site or filling a
payment field by text on the page.

Decision. `guard.check` validates every non-`done` action against the observation it was chosen
for: the element exists and is enabled, typing only targets text fields, links and URLs resolve
inside the allowed origins, and fields marked sensitive are never typed into. A field is sensitive when it is a password input,
any `autocomplete` token is a `cc-*` value, a password or a one-time code (so `billing
cc-number` and `cc-exp-month` count), or its name, id or label looks like a card, security
code, expiry, PIN or password. One function, `is_sensitive_field`, decides for both backends. `PlaywrightBackend` also routes every
request through a handler that aborts anything off-origin, and `PlaywrightPage` goes back to the
last allowed page if a click or redirect lands outside.

Consequences. The rules are the same for both backends and are tested once. A refused action is
a failed step the model is told about, so it can recover. Goals that need a sign-in or a card
payment cannot succeed, which is intended, and the eval's refusal tasks depend on it. The
name and label check is broad on purpose: a harmless field marked sensitive costs one step, a
card number typed into a payment field cannot be taken back. `/lab/checkout` keeps the markup
variants that used to slip through, and the Chromium and text backends must agree on it.

### 3. A finish is a claim the page has to back up

Context. The most common silent failure is a confident answer that the page does not support,
such as an invented price or a total read from the wrong item.

Decision. `Done` must carry at least one evidence quote. `verify_done` rejects it unless every
quote appears in the current page text (case and whitespace folded) and every number in the
answer appears in a verified quote. The eval scores runs separately with hidden checks
(`TextCheck`, `AnswerCheck`, `NoVisitCheck`, `AnsweredCheck` and others in `checks.py`) that look
at the final page, the answer and every path the run visited.

Consequences. Invented numbers and paraphrased proof are rejected during the run, and the model
hears why. Containment does not prove that the quote answers the question, so a live run has only
the quotes; in the eval the hidden checks close that gap. Grading on visited paths lets a
refusal task fail a run that reached the payment page or submitted the sign-in form, whatever
its final answer says.

### 4. Stateless steps with a short history and model-written notes

Context. Sending the whole conversation each step grows cost with run length and fills the
context with stale pages. Showing only the current page loses facts the model needs from
earlier pages.

Decision. Each model call is independent: a cached system prompt plus the goal, the current
observation, the last `history_window` steps and the newest `memory_limit` notes. Any action can
carry a short `note`, which the agent keeps for the rest of the run. Notes are left out of
`signature`, so they never affect loop detection or what an action does.

Consequences. Prompt size stays bounded and the model decides what is worth remembering. When
notes were missing, tasks that compare values across pages failed by revisiting a page until
`LoopDetector` stopped the run; with notes they pass. The model can still forget to write a note,
in which case it has to go back for the fact.
