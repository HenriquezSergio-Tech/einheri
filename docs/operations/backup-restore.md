# Backup And Restore

Einheri backups include the SQLite application database and backup metadata. They do not
include environment variables, API keys, JWT signing material, external secret files, raw
Ollama models, or arbitrary workspace source files.

Backups contain conversation history, including message text, when conversations are
enabled (the default since schema version 2). Treat backup files as private data. Deleting
a conversation does not remove it from backups made earlier. `ein backup inspect` shows
how many conversations and messages a backup holds. Backups made by 0.1.1 and earlier are
reported as predating conversation history.

Create a backup:

```bash
ein backup create
```

Inspect:

```bash
ein backup inspect ~/.local/share/einheri/backups/einheri-backup-*.zip
```

Restore requires explicit confirmation:

```bash
ein backup restore backup.zip --yes
```

Restore validates format, checksum, and schema compatibility, then atomically replaces the
configured database where the platform allows. Restoring a 0.1.1 backup upgrades it to the
current schema. Einheri 0.1.1 refuses to restore a backup made by a newer version
(`RESTORE_SCHEMA_TOO_NEW`). Stop `ein serve` before restore; Phase 6E
does not restore under an actively writing service.
