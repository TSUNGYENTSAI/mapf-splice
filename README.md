# MAPF Splice

[![CI](https://github.com/TSUNGYENTSAI/mapf-splice/actions/workflows/ci.yml/badge.svg)](https://github.com/TSUNGYENTSAI/mapf-splice/actions/workflows/ci.yml)

**A reference architecture for inserting scoped MAPF recovery into a continuously running, asynchronous AMR fleet.**

Robots plan their own routes and share the aisles through rolling reservations.
When a few of them block each other, MAPF Splice plans new paths for that group
only, replaces their plans in one step, and lets every robot carry on at its own
speed. The rest of the fleet keeps working.

<p align="center">
  <img src="docs/assets/story-media/v0.2/story-b-local-recovery.gif" width="100%" alt="R1 through R3 enter local recovery while R4 keeps working outside the group">
</p>

R1–R3 block each other and get new plans together. R4 is not part of the group: it
finishes its task and takes the next one.

<p align="center">
  <a href="https://youtu.be/ldbatjyPOHA"><img src="docs/assets/film.png" width="100%" alt="The film: Beyond MAPF, a planning and execution framework for robot fleets. Opens on YouTube."></a>
</p>

**[Watch the film](https://youtu.be/ldbatjyPOHA)** (under 5 minutes, English): which
robots plan together, how a timetable becomes an order of actions, how plans are
replaced while the fleet is running, and what is still missing. The
[30-second short](https://youtube.com/shorts/F3_LfxbWa0I) shows why hand-written rules
for giving way are not enough.

## The problem it solves

A MAPF solver returns synchronized, collision-free paths. A running fleet still has
to answer these questions:

| Question | Answer in MAPF Splice | Recorded run |
| --- | --- | --- |
| Which robots should stop? | Only the affected group. The others keep their plans, and everybody reserves cells in the same ledger. | above |
| When is a predicted cycle a real deadlock? | When the group has finished the moves it was already granted and the circular wait is still there. | [detect and confirm](docs/assets/story-media/v0.2/story-c-detect-contain-confirm.gif) |
| How do synchronized paths run on robots with different speeds? | They are compiled into actions with explicit dependencies (an ADG). A robot waits for the action it depends on, not for a clock. | [compile](docs/assets/story-media/v0.2/story-a-paths-to-actions.gif), [execute](docs/assets/story-media/v0.2/story-e-asynchronous-adg.gif) |
| How are several live plans replaced safely? | All at once or not at all. A proposal that no longer matches the fleet is rejected. | [splice](docs/assets/story-media/v0.2/story-d-atomic-splice.gif) |
| When is a recovery over? | As soon as the new plans are published. The next deadlock can be handled while the robots are still driving. | [below](#one-recovery-after-another), [long run](docs/assets/story-media/v0.2/story-f-lifelong-operation.gif) |

## How it works

```mermaid
flowchart LR
    A["Normal traffic"]
    B["Hold the group,<br/>let granted<br/>moves finish"]
    C["Plan the group<br/>with MAPF"]
    D["Replace its<br/>plans together"]
    X[" "]
    Y[" "]

    A -- stable cycle --> B
    B -- cycle gone --> A
    B -- deadlock --> C
    C --> D
    D --> A
    D ~~~ X ~~~ Y
    style X fill:none,stroke:none
    style Y fill:none,stroke:none
```

The kernel is deterministic and does not depend on a certain solver or on the
viewer. [Architecture](docs/ARCHITECTURE.md) describes the modules, the order of a
tick, and the safety invariants.

### One recovery after another

<p align="center">
  <img src="docs/assets/story-media/v0.2/story-g-successive-recoveries.gif" width="100%" alt="R1 meets R4 head-on while the first recovery is still being driven, a second splice separates them, and an idle robot makes room at the end">
</p>

R1 meets R4 head-on while R2 and R3 are still driving on their plans from the first
recovery. A second one replaces the plans of R1 and R4 only. At the end R1 is idle on
the cell that R4 needs, and is sent one cell aside. Version 0.1.0 stopped for good in
this run.

Set `relocate_idle_robots=False` if the system must not move idle robots by itself.

## Try it

You need [uv](https://docs.astral.sh/uv/getting-started/installation/); it installs a
suitable Python (3.11 or newer) if there is none.

```bash
git clone https://github.com/TSUNGYENTSAI/mapf-splice.git
cd mapf-splice
uv sync --frozen
uv run mapf-splice-inspect --lifelong-cases validation/lifelong
```

This opens the Web Inspector at `http://127.0.0.1:8765` with all seven recorded
stories. Run the tests with `uv run pytest -q`; the browser tests are skipped unless
Node.js, Playwright, and Chromium are available.

## Limits

- This is a reference implementation with a simulator, not a fleet manager. It has
  not been tested on real robots.
- Robots are points on a grid and are assumed to be able to stop at every cell.
- There is no networking, ROS, VDA 5050, or communication delay.
- Not every deadlock can be resolved, and a waiting robot has no guaranteed turn in
  dense traffic. A block that recovery cannot resolve is reported with its reason.

[Scope and non-goals](docs/V0_1.md#explicit-non-goals) has the full list.

## Documentation

- [Architecture and invariants](docs/ARCHITECTURE.md)
- [Vision, scope, and acceptance criteria](docs/V0_1.md)
- [Validation runs and results](docs/architecture/deterministic-lifelong-validation.md)
- [Demo and technical narrative](docs/DEMO_AND_BLOG.md)
- [Research behind 0.2.0](research/README.md): model checking and simulation studies
- Story media: [storyboard](docs/storyboards/V0_1_CAPTURE_STORYBOARD.md),
  [playback specification](docs/storyboards/V0_1_STORY_PLAYBACK_SPEC.md),
  [how to record it](tools/story_media/README.md)
- [Changelog](CHANGELOG.md)

## License

[Apache License 2.0](LICENSE). Vendored and external components keep their own
notices in [third-party notices](THIRD_PARTY_NOTICES.md).
