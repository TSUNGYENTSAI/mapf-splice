# Research

Two studies of the v0.1.0 kernel (`2baaa7c`). They are the reason for the change in
0.2.0: a recovery incident ends when its plans are published, not when its robots have
arrived. The reports are in Traditional Chinese; code and models are in English.

| Study | Question | Result |
| --- | --- | --- |
| [tla/](tla/README.md) | Can a group of robots get new plans while another robot keeps working? | Safe in every configuration checked. But in 227 of 300 seeded runs the first recovery never finished, because it waited for an outsider that never moved away. |
| [lifecycle/](lifecycle/README.md) | Can local recoveries follow each other in a running fleet? | Yes, if an incident ends at the splice. The new rule finished all 460 runs that had not been used for tuning; v0.1.0 finished none of the 340 it was given. |

These are records of finished work, not documentation of the current kernel. For that,
see [docs/ARCHITECTURE.md](../docs/ARCHITECTURE.md). The scripts unpack v0.1.0 from the
git history into `.cache/` and run that copy; only the maps in `scenarios/` are read
from the checkout. This needs a full clone, not a shallow one.

## Run it

The first command downloads the TLA+ tools, and a Java runtime on x86-64 Linux. On
other systems, install Java 11 or newer yourself.

```bash
uv run --frozen python research/tla/run.py setup
uv run --frozen python research/tla/run.py quick
uv run --frozen python research/lifecycle/checks.py quick
uv run --frozen python -m pytest -q research/lifecycle/tests
```

A run updates the files in `results/`. CI checks the style of this folder but does not
run it, and the package does not contain it.
