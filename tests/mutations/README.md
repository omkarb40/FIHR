# Scope-check mutations

Each module here is a pytest plugin that sabotages one server-side check. `scripts/scope_report.py` runs
the scoping tests once normally and once per mutation; a mutation counts as **caught** when at least one
test fails. They are never loaded in a normal `pytest` run.
