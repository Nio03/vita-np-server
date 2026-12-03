# Wire protocol: Vita3K ↔ vita-np-server

The SceNpMatching2 module of the Vita3K fork answers the game's Matching2 calls itself and sends
the room work to this server over one TCP connection per console. This page describes that
connection. It is a protocol of this project, not Sony's: the real NP servers spoke something else.

The server side is `np_server.py`; the client side is
`vita3k/modules/SceNpMatching2/SceNpMatching2.cpp` in the fork.

## Framing

Every message, in both directions, is one frame:

| field | type | |
|---|---|---|
| length | u32 | size of `type` + `payload` |
| type | u8 | message type, below |
| payload | bytes | depends on the type |

All integers are little-endian. Payload building blocks:

| name | encoding |
|---|---|
| `str` | u32 length + UTF-8 bytes (no NUL) |
| `bytes` | u32 length + data |
| `int_attrs` | u16 count + count × (u16 attr id, u32 value) |
| `bin_attrs` | u16 count + count × (u16 attr id, `bytes`) |

## Client → server

| type | name | payload |
|---|---|---|
| 1 | HELLO | `str` npid (the user's online ID), u32 protocol version (1) |
| 2 | CREATE_JOIN_ROOM | u32 req, u32 worldId, u64 lobbyId, u16 maxSlot, u32 flagAttr, `int_attrs` searchable, `bin_attrs` searchable, `bin_attrs` external, `bin_attrs` internal, `bin_attrs` member internal, u8 team |
| 3 | SEARCH_ROOM | u32 req, i32 option, u32 worldId, u64 lobbyId, u32 range start (1-based), u32 range max, u32 flagFilter, u32 flagAttr, u16 n + n × (u8 operator, u16 attr id, u32 value), u16 n + n × (u8 operator, u16 attr id, `bytes`), u16 n + n × u16 attr id |
| 4 | JOIN_ROOM | u32 req, u64 roomId, `bin_attrs` member internal, u8 team |
| 5 | LEAVE_ROOM | u32 req, u64 roomId |
| 6 | SEND_ROOM_MESSAGE | u32 req, u64 roomId, u8 castType, u16 n + n × u16 destination member id, `bytes` message |
| 7 | SET_ROOM_DATA_EXTERNAL | u32 req, u64 roomId, `int_attrs` searchable, `bin_attrs` searchable, `bin_attrs` external |

`req` is the request id the game got back from the Matching2 call; the response carries it back.
Integer search operators are the Vita's: 1 EQ, 2 NE, 3 LT, 4 LE, 5 GT, 6 GE. Option bit 0x10 asks
for random order. Cast types: 1 broadcast, 2 unicast, 3 multicast, 4 multicast to a team.

## Server → client

| type | name | payload |
|---|---|---|
| 100 | HELLO | `str` banner |
| 101 | RESPONSE | u32 req, u16 event, i32 error code, then the body of the event (none when the error code is not 0) |
| 102 | ROOM_EVENT | u64 roomId, u16 event, u8 cause, then the body of the event |
| 103 | ROOM_MESSAGE | u64 roomId, u16 source member id, `str` source npid, u8 castType, `bytes` message |

**Response bodies**, by the Matching2 request event they answer:

| event | request | body |
|---|---|---|
| 0x0101 | CreateJoinRoom | room (internal) |
| 0x0102 | JoinRoom | room (internal) |
| 0x0103 | LeaveRoom | u64 roomId |
| 0x0106 | SearchRoom | u32 range start, u32 total found, u16 count, count × room (external) |
| 0x0108 | SendRoomMessage | none |
| 0x0004 | SetRoomDataExternal | none |

- **room (internal)**: u64 roomId, u32 worldId, u64 lobbyId, u16 maxSlot, u32 flags, u16 owner
  member id, u16 own member id, u16 member count, count × member, `bin_attrs` internal.
- **room (external)**: u64 roomId, u32 worldId, u64 lobbyId, u16 maxSlot, u16 current members,
  u32 flags, `str` owner npid, `int_attrs` searchable, `bin_attrs` searchable, `bin_attrs` external.
- **member**: u16 member id, `str` npid, u64 join date (µs), u8 team, u32 flags (0),
  `bin_attrs` member internal.
- **flags**: the room's flagAttr, plus 0x20000000 (FULL) when every slot is taken.

**Room events:**

| event | name | body |
|---|---|---|
| 0x1101 | MemberJoined | member |
| 0x1102 | MemberLeft | member |
| 0x1105 | OwnerChanged | u16 previous owner, u16 new owner |

Causes: 0 none, 1 leave action, 5 member disappeared (its connection closed).

**Error codes** (negative i32, as the game sees them): 0x80550C25 room not found, 0x80550C26 room
full or closed.

## Server behaviour

- The first member of a room is member 1 and its owner. When the owner leaves, the next member in
  join order becomes owner and the others get OwnerChanged.
- A room with no members is destroyed. A closed connection removes its member with cause 5.
- Room messages go to the other members only, never back to the sender.
- SearchRoom skips the client's own room and filters on flags, integer attributes and binary
  attributes.
- Joining or creating a room while in one leaves the old room first.
- Not implemented: lobbies, signaling (peer-to-peer connections), room chat, room and member data
  other than the above, passwords, kick-out and owner grant. Games that need them will fail those
  calls.

## Versioning

HELLO carries the protocol version (1 today). A change that breaks old clients must raise it, so
the server can refuse or adapt.
