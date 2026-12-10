# Contributing to TerraSync

Use the development setup in [Setup](docs/SETUP.md). Keep Flask, MySQL, and browser JavaScript compatible with current routes and existing records. Add numbered MySQL migrations for persistent changes and update the fresh schema to match.

Submit changes in small commits. Run `python -m unittest discover -s tests -v` and the MySQL lifecycle tests for changes to permissions, workflow, migrations, evidence, deadlines, or job delivery. Exercise the browser demo for changes to the workspaces. Use synthetic fixtures and document provider checks that were unavailable in your environment.
