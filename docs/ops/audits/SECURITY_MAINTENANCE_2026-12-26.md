# CTH security maintenance — 2026-12-26 UTC

The maintenance took place on the evening of December 25 Pacific time. It covered the administration Mac, production host packages, and GitHub deployment credentials. No CTH application release or documentation publication was run during this maintenance.

## Changes completed

| Area | Change | Verification |
| --- | --- | --- |
| Administration Mac | Updated to macOS Tahoe 26.7.5 for CVE-2026-114015. [Apple advisory](https://support.apple.com/en-ca/150286) | Verified the running version after restart. The CTH workspace was mounted and production was reachable over Tailscale. |
| Grafana | Upgraded 13.3.2 to 13.3.4 for CVE-2026-142621 (SQL Expressions remote code execution) and CVE-2026-130389 (Explore cross-site scripting). Verified a configuration and database backup before the upgrade and restored the package hold afterward. [Grafana release notes](https://github.com/grafana/grafana/releases/tag/v13.3.4) | The running version and database health passed. The owner confirmed authenticated dashboard access. |
| Ubuntu kernel | Installed and booted `5.15.0-217-generic` (Ubuntu package `5.15.0-217.227`), which fixes CVE-2026-139281, the IPv6 firewall bypass. The previous kernel remained available. [Canonical advisory](https://ubuntu.com/security/CVE-2026-139281) | A new boot ID and the running version confirmed the reboot. CTH health passed, PostgreSQL accepted connections, Redis responded, and NGINX, Grafana, Prometheus, and Loki were active. |
| Dirty Wrap mitigation | The reboot made the existing kernel TLS module load block effective. [CVE-2026-145930](https://ubuntu.com/security/CVE-2026-145930) | The `tls` module was unloaded after boot. A dry run of the module loader confirmed the block. A permanent kernel fix remains open. |
| GitHub deployment credentials | Rotated the three credentials for CI operations, guide publication, and application releases into the branch-restricted GitHub `Production` environment. Removed the old repository-level secrets and revoked the corresponding public keys on the host. | Verified all three secrets are present in `Production` and absent at repository scope. Each replacement retained its existing forced-command restrictions. The docs key passed read-only transport and status checks. The release key authenticated and the release guard required its usual evidence. |
| Tailscale | Upgraded the production daemon from 1.104.5 to 1.106.6. [Tailscale changelog](https://tailscale.com/changelog) | A new SSH connection confirmed the running daemon version, CTH public health returned HTTP 200, and the boot ID was unchanged. The [post-update GitHub Actions SSH smoke test](https://api.github.com/repos/timwonderer/classroom-token-hub/actions/runs/51919716144) passed on `main`, including SSH host-key verification and production authentication. |

## Access and firewall verification

The owner enabled the Cloudflare Access gate for maintenance and removed it afterward. While it was active, signed-out app and Grafana requests reached Cloudflare sign-in. After removal, the teacher, student, and sysadmin sign-in pages were public again. Grafana redirected signed-out browsers to sysadmin sign-in and returned HTTP 401 for the signed-out API check. The public status page remained reachable. [Operations domain](../../DOMAIN/DOM-OPS-001_OPERATIONS_DOMAIN.md#application-availability-gate)

The attached DigitalOcean firewall rules were applied with no pending changes. Inbound web traffic was restricted to the current [Cloudflare IP ranges](https://www.cloudflare.com/ips/). From the administration Mac, direct public connections timed out for SSH, web, and the sampled database and monitoring services. The proxied health request returned HTTP 200, and SSH over Tailscale worked. No firewall settings changed during these checks. [Production host network](../PRODUCTION_HOST_NETWORK.md)

## Still open

- **Permanent Dirty Wrap fix.** Keep the module block in place and track Canonical's Ubuntu 22.04 kernel fix for CVE-2026-145930. The running kernel's IPv6 firewall fix is distinct from the verified Dirty Wrap mitigation. Recheck the running kernel and module state when a fixed build is installed.
- **First full workflows after key rotation.** Verify the next authorized user-guide publication and application release end to end. The SSH and guard checks covered the replacement keys without running either publishing workflow.

The hourly upstream security watch continues and alerts on material changes affecting CTH.
