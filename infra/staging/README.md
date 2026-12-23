# Owner-attended staging in GitHub Actions

Select an application SHA that includes the local WebAuthn cutover migration
(`fa23d9ce07a1`). The workflow checks the selected commit before allocating a
Droplet. Pre-cutover installers expect Passwordless.dev settings and need the
setup instructions from their own release.

**Offline-tested implementation. Live use requires separate Phase C approval.** Begin on the [Phase C checklist](phase-c.md). Each manual dispatch approves one exact application SHA and asks the enrolled provider account for one SFO3 Premium AMD Droplet. The owner is responsible for verifying cleanup when available and before authorizing another run. The hosted runner checks out the controller from the protected workflow SHA. The approved application checkout supplies the canonical [B2 installer](../../docs/self-hosting/reference-installation.md).

## Prepare the repository and staging account

1. Use a separate staging project (it need not be the default project), VPC, SSH key and firewall. An existing DigitalOcean team is supported. Projects organize resources; they do not make a team token production-inaccessible. For an owner who does not want a team token in GitHub, use the manual handbook path below. For Actions, explicitly enroll the team and staging project, use minimal read/allocation scopes plus `project:assign_resource`, and omit all deletion scopes. The controller assigns only the exact Droplet ID returned by this run to that project; it never changes the default project. Keep PostgreSQL, Redis and Gunicorn private. Allow HTTPS only from the reviewed Cloudflare IPv4 ranges and key-only SSH from the approved management source. A standard GitHub runner has rotating public addresses; public TCP/22 requires explicit owner opt-in. Ordinary unrestricted outbound rules are supported and still included in the enrolled rule digest. No workflow modifies firewalls or production resources.
2. Publish the reviewed workflow on the protected default branch. Set **repository variable** `CTH_STAGING_OWNER` to the authorized owner's GitHub login. Restrict all three staging environments to that branch and keep secrets scoped to their respective environment. A push or PR cannot start this staging workflow. An Actions re-run of a previous dispatch cannot allocate a second Droplet.
3. In the **`cth-staging-cloud` environment**, set secret `DO_STAGING_TOKEN` and variable `DO_STAGING_POLICY` to a JSON object matching the staging enrollment. Use actual checked values; zeroes and angle brackets below are placeholders.

   ```json
   {
     "team_uuid": "<enrolled-team>",
     "project_uuid": "<staging-project>",
     "vpc_uuid": "<staging-vpc>",
     "image_id": 0,
     "ssh_key_id": 0,
     "firewall_id": "<staging-firewall>",
     "allow_public_ssh": true,
     "firewall_rules_sha256": "<approved-rules-sha256>"
   }
   ```

   Select the numeric ID of the public Ubuntu 22.04 x64 image in SFO3. Compute the firewall digest from the provider's exact `inbound_rules` and `outbound_rules` arrays in an object using compact JSON separators and sorted keys; preserve list order. Apply the firewall to the exact staging tag `cth-ephemeral-staging`. Set `allow_public_ssh` to true only when the owner has approved public key-only SSH on TCP port 22 for the standard hosted runner. Review expected staging cost and human cleanup ownership before dispatch. The cloud environment is used for allocation only.
4. In the **`cth-staging-install` environment**, set up an owner approval hold before releasing credentials. The same owner may dispatch and approve. Leave “Prevent self-review” unchecked for this arrangement. The hold lets the owner set the proxied staging DNS A record, confirm the firewall attachment and enter the fresh, independently observed host pin after allocation. Confirm that the repository plan supports the hold before any live run.
5. Prepare this install environment's variables and secrets. The [guest enrollment procedure](bootstrap.md) defines the formats and trust boundaries. Only the guest installation step receives these values. The install job receives no cloud API token.

   | GitHub type | Names |
   | --- | --- |
   | Variables | `STAGING_HOSTNAME`, `STAGING_ADMISSION_HOSTNAME`, `STAGING_MARKETING_URL` |
   | Secrets | `STAGING_HOST_PIN`, `STAGING_SSH_PRIVATE_KEY`, `STAGING_TURNSTILE_SITE_KEY`, `STAGING_TURNSTILE_SECRET_KEY`, `STAGING_ORIGIN_CERT`, `STAGING_ORIGIN_KEY` |
   | Optional, only for explicitly authorized acceptance | Variables `STAGING_ACCEPTANCE_PATH`, `STAGING_ACCEPTANCE_SHA256` and secrets `STAGING_ACCESS_CLIENT_ID`, `STAGING_ACCESS_CLIENT_SECRET` |

   `STAGING_MARKETING_URL` is an optional override. The staging hostname determines the WebAuthn origin.

   Use dedicated staging DNS, origin TLS, Cloudflare-proxied HTTPS and restricted Access admission and authentication provider registrations. Select an application-relative acceptance script at the approved SHA and verify its hash before setting both acceptance variables. Omit that pair to install without executing synthetic scenarios.

## Run, inspect and close

1. In the DigitalOcean staging console, check that there are no outstanding Droplets or unresolved billable leftovers from the previous run. Select **Owner-attended CTH staging** on the default branch, enter the exact approved 40-hex application SHA, choose the reference profile, and confirm both dispatch checkboxes. Keep the GitHub run ID and selected resource profile handy.
2. As soon as a valid create response arrives, the allocation step records the **numeric provider ID** in job outputs and the run summary. Match it with the provider console and the run-specific label. If no numeric receipt arrives, a timeout may still have allocated a resource. Stop further dispatch and reconcile the account manually. Never use a matching name or tag by itself as deletion authority.
3. Before releasing the install job, use the provider console to independently obtain the SSH host key and installation UUID for that exact Droplet. Point the proxied staging A record at the verified guest IPv4 and confirm the firewall attachment. Update `STAGING_HOST_PIN` in the protected install environment for this run and then approve the waiting job. A previous run's host key or an unverified network scan is insufficient. Installer stdout contributes only allowlisted completed stage names to the summary. Preserve the resulting install and cleanup statuses; never paste raw secrets, logs, classroom records or audit events into the run.
4. Configure `cth-staging-first-use` with the owner as required reviewer, self-review permitted, main-only deployment and no secrets. After successful installation this job waits while the owner follows the [first-use and recovery procedures](../../docs/self-hosting/operations.md). Approve after recording successful checks, or reject if incomplete or failed. Billing continues during the hold. Installation failure skips the hold. The closeout job reports the resource ID for manual destruction. If it never runs, consult the creation receipt and DigitalOcean activity directly.
5. **After every run**, match the numeric ID and creation activity to the staging project, inspect attached resources and complete any required recovery checks. Personally destroy the verified Droplet in DigitalOcean and confirm absence. Inspect volumes, snapshots, backups and reserved IPs, retire per-run credentials and record the time and disposition. Leave the exercise open if ownership is uncertain. Billing can continue until destruction.

To keep cloud API credentials out of GitHub, use the [manual handbook rehearsal](controller.md#rehearsal-with-one-digitalocean-team).
