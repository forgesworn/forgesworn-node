# Private Git hosting with Docker Compose

The optional Git service runs ngit-grasp in GRASP-08 private mode. It shares
one set of readers across the entire instance. Every member can read every
repository. Repository maintainers control pushes. Use a separate instance
for a different group of readers.

The operator supplies the Linux host, Git image, domain, TLS proxy, storage
and membership list. This overlay is off by default. Enabling it adds no
hosted ForgeSworn endpoint. It does not configure the proxy or publish Git
through the room Link edge.

## Prepare the server

1. Build the Linux image for the host architecture from a verified ngit-grasp
   3.2.0 checkout with the upstream Dockerfile. Check the tag object and
   commit against the maintainer's signed release references. Record the
   source commit and resulting image ID. Give it the local tag
   `forgesworn/ngit-grasp:3.2.0-local`. Keep a copy of the verified image
   for disaster recovery and compare the image ID after loading it.
   Compose uses `pull_policy: never`. The tag alone does not identify the build.
2. Choose a dedicated hostname different from the node and TURN names.
   Point DNS at your TLS proxy. Forward HTTPS and WebSocket traffic to
   `127.0.0.1:7334` on the same machine. Preserve the external hostname
   and scheme. The proxy is responsible for the certificate and renewal.
   Keep port 7334 on loopback. Review the proxy's request size and timeout
   limits for Git transfers.
3. Decide who can read the project. Setup includes all node owner public
   keys. Each additional collaborator is a Git member only. Keep unrelated
   repositories on a separate service. Review obligations for your intended
   users and jurisdiction before expanding membership or adding peers.

## Configure members

On a configured installation, run the following between calls. On a fresh
installation, add the Git options to the [normal setup](../README.md).
Setup can apply other node changes as well.

```sh
./bin/forgesworn-node setup --git --git-host git.example.org \
  --git-collaborator "$FIRST_NPUB" --git-collaborator "$SECOND_NPUB"
./bin/forgesworn-node doctor
./bin/forgesworn-node verify --git
```

Replace the example hostname with your own. Setup accepts npubs and 64-digit
hexadecimal public keys. It prints the resulting public member list and checks
the rendered configuration and local image before writing `.env`. The
`GIT_NODE`, `GIT_HOST`, `GIT_COLLABORATORS` and `GIT_PRIVATE_MEMBERS` fields
select the profile and record the membership. Keep this file private.

- Omitting collaborator options on a later setup preserves the saved list.
- Supplying one or more `--git-collaborator` options replaces the full list
  of additional members. Repeat the option for everyone who should remain.
- Use `setup --git --git-owners-only` to clear all additional members.
  Check the running service and test access with the affected users after
  a membership change. Existing clones stay with the people who made them.

## What the checks cover

Run `verify --git` separately from the node and room checks. It uses
`https://GIT_HOST` by default. Supply `--git-host HOST` for a different
hostname or `--git-origin http://127.0.0.1:7334` for a local check.
A loopback check leaves the proxy, public DNS and certificate untested.
Use `--ca-file FILE` for a private CA. With HTTPS, `--public-ip IPV4`
connects directly to that address while retaining the Git hostname.

| Check | What the operator can confirm |
| --- | --- |
| G1 | The WebSocket handshake is valid. An unsigned subscription receives an authentication request. Git HTTP discovery requires authentication and NIP-11 advertises GRASP-08. |
| G2 | `doctor` compares the running container with Compose, including the configured loopback bind. Confirm the actual listener and firewall separately on the host. |
| G3 and G4 | The NIP-11 response omits GRASP-05, GRASP-06, GRASP-03 and Blossom servers. |
| G12 | The landing page, NIP-11 and optional NIP-05 document are checked for repository references. Repeat `--git-repository-name NAME` for known names. NIP-05 may list only the root identity. |

The public checks use no member session. Before relying on the instance,
use a disposable repository to confirm an authorised push and clone. Review
the public pages yourself for project details that a pattern check can miss.

## Operating the service

The operator can read the stored repositories. Private mode controls access.
It does not encrypt repository contents on the server. Public hostnames,
landing pages and relay metadata are visible outside the group. The service
and proxy can receive IP addresses and public keys. Limit logging and
retention, and restrict access to the logs.

- **Announcements and peers (G5 and G6).** Keep the `relays` and `clone` tags
  in repository announcements limited to your own service. Review kind 30617
  announcements as a member after every `ngit init` and regularly thereafter.
  External URLs can trigger synchronisation or send data to another operator.
  The supplied overlay disables GRASP-06, Sync Plus, mirroring and Blossom.
  These settings do not validate a member's announcement. Treat adding a
  peer as extending access to the whole instance. Review its operator,
  membership and relay identity before making that change.
- **Membership (G7 and G11).** Compare the printed list with the project
  roster. Review event authors as a member and investigate unexpected keys.
- **Capacity.** The overlay sets a 256 MiB Git HTTP body limit, a 1 GiB
  memory limit and capped Docker logs. Check both proxy and service limits
  before importing a large repository. Monitor free space on `/data`.

## Backup, restore and removal

The named `git-state` volume at `/data` holds repositories, relay data and
the relay identity. With the overlay enabled, `backup` includes the volume
as `git`. Allow space for the unencrypted snapshot, encrypted output and
any staged restore. Keep the matching private configuration and local
image separately. Follow the [backup guide](backups.md).

`backup-check` rehearses extraction without stopping writers. Both
`backup-check` and `restore` reject archives whose Git profile differs
from the destination. After restoring, confirm the relay identity, project
membership and a clone from an existing repository.

To remove the service, take and check a backup, then run
`./bin/forgesworn-node down` **while the Git profile is still enabled**.
This stops the whole node. Set `GIT_NODE=false` in `.env`, remove the Git
proxy route and run `./bin/forgesworn-node up`. Update members' remotes.
The named volume is retained. Later backups with Git disabled omit it.
