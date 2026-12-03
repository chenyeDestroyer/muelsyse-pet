# Security and local data

Report vulnerabilities privately to the repository owner. Do not post credentials or real conversation logs in issues.

Keep `.env`, `.secrets/`, `data/`, databases, model caches, uploads, transcripts and evaluation reports local. `.env.example` contains placeholders only. Each user supplies their own provider credentials. The application listens locally; do not expose its port to the Internet.

Use `python tools/prepare_release.py --output <new-empty-directory>` to generate a source-only release and scan it against locally configured secrets. The exporter excludes development history and personal course notes. It never pushes Git history. Review the resulting audit report before publishing. Automated scanning reduces risk; it does not prove the absence of every possible secret.

If a real key was ever published, revoke it at the provider and issue a new one; deleting the file from the latest commit is insufficient.
