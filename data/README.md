# Data policy

Raw SQLite databases, saved HTML/JSON, review text, images and crawl logs are not
stored in Git. Put local databases in `gallery_databases/`; this directory is
ignored. Each database must remain an immutable sequence of crawl snapshots.

The repository includes only a static demonstration report and small aggregate
coverage tables. For a reproducible private deployment, store versioned database
artifacts outside the source repository and record checksums, crawl time, source
site and schema version in an artifact manifest.
