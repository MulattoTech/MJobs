# Private retention configuration in local backups

The ordinary `python -m cli.local_backup backup` command continues to capture the existing database, documents and allowlisted runtime settings. It omits the private retention configuration by default.

If retaining the configured retention paths is necessary, add `--include-retention-config` to the backup command and choose a new archive inside an already private, owned directory. This option captures only the `MJOBS_TRANSIENT_RETENTION_CONFIG` setting into the checksummed `configuration/retention.json` member. It never stores other environment entries in that member. The existing browser-cookie exclusion and runtime setting allowlist remain in effect. This option does not add credential files or extend the separate profile JSON exporter. The normal logical database backup continues to contain its existing stored records.

The destination must pass the existing platform owner, permission and link checks. The complete archive is checked again during verification. An unsafe destination, missing setting, duplicate JSON key, unsupported field, invalid rule, or content exceeding 16 KiB refuses capture. Validation and formatted-size checks happen before the database dump or document copy. Errors and completion notices do not print retention paths or setting values.

This member can contain private local paths. Keep the whole archive private and include it in the same private preservation policy as its database and documents. The archive validator checks container POSIX path syntax and the reviewed retention rule structure. It does not inspect those paths on the current host or establish that running the policy would be safe there.

Verification checks the optional member's size, checksum, private archive boundary and configuration structure. Restore preserves the original archive for manual review but never applies this setting to the target environment or starts retention. Review and configure a recovered installation through its supported configuration path separately. The existing fresh-target restore, workspace-mode, external-submission and upload-permission gates continue to apply.

Qualification uses synthetic archives, mocked Docker capture and the existing backup regression suite. It does not stop a real application, read a live container environment, or run a retention sweep.
