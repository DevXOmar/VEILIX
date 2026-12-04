# VEILIX

- Use Python 3.12 and run tools through uv with the committed lockfile.
- Check changes with `make lint test`. Update PROGRESS.md after verified milestones.
- Keep authorization, query validation, masking and auditing in the gateway. UI and CLI use the HTTP API.
- Deny unresolved queries and withhold disclosures when audit persistence fails.
- Keep source databases read-only at runtime. Provision fixtures explicitly with separate credentials.
- Keep secret values, raw samples, generated databases and dataset shards out of version control.
- Report results from executed checks and identify skipped checks.
