# Private git service (optional overlay)

`compose.git.yaml` adds one service, `git`, running [ngit-grasp](https://ngit.dev) in GRASP-08
private mode. It is a closed git remote for the people you name, reached over Nostr (NIP-42
for the relay, NIP-98 for git over HTTP). It is not a public GRASP and cannot become one
through `.env`: the settings that make it private are written in the overlay file itself.

Opt in with `./bin/forgesworn-node setup --git --git-host GIT_HOST --git-collaborator NPUB`.
Setup sets `GIT_NODE=true`, `GIT_HOST`, `GIT_COLLABORATORS` and `GIT_PRIVATE_MEMBERS` in
`.env`, prints the member list, and selects the overlay the way it selects Fray and Link home.
`GIT_PRIVATE_MEMBERS` is `OWNER_KEYS` plus the named collaborators as npubs, because ngit-grasp
reads npubs, not hex. Do not edit it by hand; run setup again.

## What the overlay fixes

- `NGIT_PRIVATE_MODE=true`, `NGIT_GRASP06_ENABLE=false`, `NGIT_SYNC_PLUS_ENABLED=false`,
  `NGIT_MIRROR_MODE=off`, `NGIT_BLOSSOM_ENABLED=false`. No Blossom proxy or relay-owner key
  variable is set.
- `NGIT_BIND_ADDRESS=127.0.0.1:7334`. The image entrypoint binds `0.0.0.0` when this is unset,
  and the service uses host networking, so removing the line would expose plain HTTP on every
  interface (guard G2).
- `NGIT_TRUSTED_PROXY_CIDRS=127.0.0.1/32` and `NGIT_PRIVATE_PUBLIC_ORIGIN=https://GIT_HOST`,
  so credentials bind to the public name.
- One named volume, `git-state`, mounted at `/data`. It holds `.relay-owner.nsec` (mode 0600),
  `git/` and `relay/`.
- The bundle's log cap and `no-new-privileges`, a read-only root file system, and only the
  three capabilities the entrypoint needs to create directories and drop to UID 10001.
- A body limit of 256 MiB and a 1 GiB memory limit. Receive-pack bodies are buffered in memory,
  so raise both for the first push of a large repository, or push its history in steps.

## The image

The overlay names `forgesworn/ngit-grasp:3.2.0-local` and never pulls it. Build it yourself
from the release tag after checking the tag against the maintainer's signed NIP-34 repository
state (kind 30618) from at least two independent sources of the maintainer's key. Compare the
event's `refs/tags/vX.Y.Z` value with `git rev-parse vX.Y.Z` (the tag object) and its `^{}` value
with `git rev-parse vX.Y.Z^{commit}`. Build with the repository's own Dockerfile (it uses
`cargo build --locked`) and `--platform` set to the host's architecture.

Open design point: a locally built image has no registry digest. Pin it by digest for other
operators once it is published somewhere you control. Until then, keep the `docker save` tarball
and its SHA-256, and compare the image ID after every load.

## Proxy and DNS

The bundle does not write proxy configuration for the git host. Point your own TLS proxy at
`127.0.0.1:7334`, WebSocket and HTTP, with a certificate for `GIT_HOST` alone. Keep access logs
off or count them as personal data (below). Open no firewall port for 7334.

## Who may use it: the conditions that keep it closed

A closed service is still a service its members share, and whether UK online safety law
applies to it depends on who you admit. This is operating guidance, not legal advice.

- **Members are people working on the project, and every repository is project work.** An
  operator carrying on a project, with the people who work on it (volunteers included), is the
  case the internal business exemption was written for. Family and friends have no exemption
  and are regulated only if the service has UK links. Admitting anybody else makes it a public
  service. Any other member or repository needs your own decision and a fresh legal check.
  Setup prints the member list so you can read it.
- **Keep personal or unrelated repositories off a shared instance.** Host them as plain bare
  repositories over SSH that only their owner can reach, with no git daemon, HTTP or web front.
  Giving anyone else a read route moves them back under the first rule.
- **Private mode is access control, not encryption.** The operator can read everything hosted,
  and the relay-owner key sits in `/data`.
- **Private mode is one trust domain for the whole instance.** Every member can read every
  repository on it. Push rights still follow each repository's maintainers.
- **Unless the use is purely household, you are a controller for what the server logs**
  (npubs and IP addresses). Keep logs short or off.
- **Each operator is the provider of their own instance.** Whether the exemption holds for an
  instance depends on that operator's own relationship to the project, not on a peer's.
- **The public surface stays free of content.** The hostname, NIP-11 document, landing page and
  NIP-05 file are public by design. They must show no repository names or member-authored
  content (guard G12).
- **Never list a public relay, another clone URL or another GRASP in an announcement** (G5,
  G6). Proactive sync reads the `relays` and `clone` tags of every accepted announcement,
  imports strangers' events and fetches PR code from those URLs onto your server, and cannot be
  switched off. Naming a GitHub URL as a clone URL also lets the git helper force or delete
  GitHub refs.

### Peering with another operator

- Listing another GRASP-08 relay in any announcement makes that relay's operator a reader of
  everything on yours, because its NIP-11 key joins your member set.
- Your instance imports what a peer holds for the shared repositories, so your closed status
  depends on the peer's guards. Peer only with operators you would admit as members for the same
  project. Pin each peer's NIP-11 `pubkey`, run these checks against the peer from outside
  (`verify --git --git-origin https://PEER_HOST`), and on a failure stop pushing to it and
  re-sign your announcements without it. Removing it from the announcements is the only stop.
- With a peer, the guards change: G5 means every announcement names exactly the two hosts, G6
  means no GRASP-08 relay but those two with each NIP-11 `pubkey` equal to its recorded value,
  and G7 means the members are exactly the people plus the pinned relay-owner keys.

## Guards and what `verify --git` checks

`./bin/forgesworn-node verify --git [--git-host HOST] [--git-origin URL] [--public-ip IPV4]
[--git-repository-name NAME]` runs the checks that need no member session:

| Guard | Check |
| --- | --- |
| G1 | An unauthenticated `REQ` is refused with `auth-required:`; `info/refs` without credentials gives 401; NIP-11 lists GRASP-08. |
| G2 | Nothing answers on port 7334 at the public IPv4 address. Run it on the host. Reported "not tested" when no public address is known or the origin is not https. |
| G3, G4 | NIP-11 lists neither GRASP-05, GRASP-06 nor GRASP-03, and names no Blossom server. |
| G12 | The landing page, NIP-11 and NIP-05 show no repository path, `.git` name, `nostr://` URL or any name given with `--git-repository-name`, and NIP-05 lists only the root identity. |

`--git-origin http://127.0.0.1:7334` checks a loopback instance, for example from inside the
container's network namespace. Setup runs the same checks at the end when the overlay is on.

Checks that need a member session are not automated here:

- **G5 and G6, checking announcements.** After every `ngit init`, and nightly, connect as a
  member and query kind 30617 events. Every one must have a `relays` tag and a `clone` tag
  naming only your git host, and no other GRASP-08 relay. Alert on anything else. `verify --git`
  prints a stub for this check; it does not run it.
- **G7.** Read the member list that setup prints. Members are only people working on the
  project.
- **G11.** Nightly, as a member, query for events whose author is not a named member. There
  must be none.
- **G8 to G10** belong to the static read-only copies and public coordinates, which this overlay
  does not provide.

## Backup and restore

`backup` and `restore` include the `git-state` volume as the `git` entry when the overlay is on.
An archive carries it only when the saved profile selects the overlay, and restore refuses an
archive whose profile differs. Backup stops the writers first, as for the other volumes. The
relay-owner key travels only inside the encrypted archive and is never printed or copied out on
its own. Losing it means a new service identity with the repositories unaffected; a leak is
fixed by rotating it.

Git data is not garbage collected, so the volume only grows. Check free disk against the size of
the volume and its staged copy before enabling backup on a small host, or leave `git/` out of
the on-host archive and rebuild it from mirrors held elsewhere.

## Rollback

`./bin/forgesworn-node down`, set `GIT_NODE=false`, remove your proxy drop-in, keep the last
encrypted archive, and remove the git remote from each member's clones. The `git-state` volume
stays until you remove it yourself.
