# vita-np-server

[![License: GPL-2.0](https://img.shields.io/badge/license-GPL--2.0-blue)](LICENSE)
[![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue)](https://www.python.org/)

A small NP Matching2 room server for [Vita3K](https://github.com/Vita3K/Vita3K). With it, PS Vita
games that pair players through Matching2 rooms can find each other again, years after Sony's
servers went away.

It was built for, and tested end to end with, **Uncharted: Fight for Fortune**: two Vita3K
instances found each other, played a full online match and unlocked the online trophy. See
[fight-for-fortune-revival](https://github.com/Nio03/fight-for-fortune-revival).

> Needs the Vita3K fork at [Nio03/Vita3K](https://github.com/Nio03/Vita3K/tree/online) (branch `online`).
> Upstream Vita3K has no Matching2 client yet.

## What it does

- Keeps rooms and their members: create, search (flags, integer and binary attributes, random
  order), join, leave, external room data.
- Sends room events: member joined, member left, owner changed.
- Relays room messages between members. Many games run the match itself over these messages.
- Writes every frame in both directions to a JSONL capture, so it doubles as a traffic
  interceptor for reverse engineering a game's online protocol.

It is one Python file, standard library only.

## Run it

```
python np_server.py [--host 127.0.0.1] [--port 31313] [--log np_traffic.jsonl] [-v]
```

Python 3.8 or newer. `-v` prints every frame, room messages included.

## Set up Vita3K

In the fork, **Settings > Network**:

- **PSN Signed In**: checked.
- **NP Server**: the server's `host:port`, for example `127.0.0.1:31313`.

With an NP server set, games see the system as **online** (not only signed in), which some games
require before they open their online modes. Leave it empty and nothing changes: the system stays
offline.

Each console must have a **different user name**: it is the online ID the other players see.

## Playing with people on other computers

1. One person runs the server with `--host 0.0.0.0`.
2. The others reach it through a virtual LAN (Tailscale, ZeroTier) or a forwarded TCP port, and
   set **NP Server** to that address.

There is **no authentication**: anyone who can reach the server can use any name. Run it for
friends, not on the open internet.

## Using it for other games

The fork implements these Matching2 calls: Init, Term, CreateContext, DestroyContext,
ContextStart, ContextStop, AbortRequest, RegisterContextCallback, RegisterRoomEventCallback,
RegisterRoomMessageCallback, SetDefaultRequestOptParam, GetServerLocal, GetWorldInfoList,
CreateJoinRoom, SearchRoom, JoinRoom, LeaveRoom, SendRoomMessage, SetRoomDataExternal and
GetRoomMemberIdListLocal.

Not implemented yet: lobbies, **signaling** (the peer-to-peer connections that real-time games
open between consoles), room chat, room and member internal data, passwords, kick-out and owner
grant. A game that relies on them will fail there.

Matching2 is often only half of a game's online. Many games also talk to their own HTTP servers,
which need a server of their own; the fork's **HTTP Redirect** setting sends a game's HTTP and
HTTPS requests to it. Fight for Fortune needed both.

To look at a new game, run it against this server and read the Vita3K log: every Matching2 call
and event is logged with an `[M2]` prefix, and the JSONL capture holds the room traffic.

## Test

With the server running:

```
python test_np_server.py [port]
```

Two fake consoles search, create, join, exchange room messages and leave.

## Docs

- [docs/PROTOCOL.md](docs/PROTOCOL.md): the wire protocol between Vita3K and this server.
- [docs/matching2-notes.md](docs/matching2-notes.md): Matching2 as a retail game uses it: structure
  layouts, callback signatures and the matchmaking flow, read from the game's code.

## Related

- [Nio03/Vita3K](https://github.com/Nio03/Vita3K/tree/online), branch `online`: the emulator side.
- [fight-for-fortune-revival](https://github.com/Nio03/fight-for-fortune-revival): the game server
  for Uncharted: Fight for Fortune, and the full story.
- [RPCN](https://github.com/RipleyTom/rpcn), the PSN server of RPCS3, is the mature version of
  this idea for the PS3.

## License

[GPL-2.0](LICENSE), like Vita3K.

This project is not affiliated with Sony Interactive Entertainment.
