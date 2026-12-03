#!/usr/bin/env python3
"""vita-np-server: an NP Matching2 room server for Vita3K.

The SceNpMatching2 module of the Vita3K fork connects here over TCP (Settings > Network > NP Server,
host:port; port 31313 by default). The server keeps rooms and members, answers CreateJoinRoom,
SearchRoom, JoinRoom, LeaveRoom and SetRoomDataExternal, sends room events (member joined/left,
owner changed) and relays room messages, which is how games such as Uncharted: Fight for Fortune
pair players and sync a match.

Every frame in both directions is written to a JSONL capture (--log), so it is also a traffic
interceptor: room messages are logged as text (games send C strings) and hex.

Frame: u32 length (type + payload), u8 type, payload, little-endian. See docs/PROTOCOL.md.
"""

import argparse
import asyncio
import itertools
import json
import random
import struct
import sys
import time

C_HELLO = 1
C_CREATE_JOIN_ROOM = 2
C_SEARCH_ROOM = 3
C_JOIN_ROOM = 4
C_LEAVE_ROOM = 5
C_SEND_ROOM_MESSAGE = 6
C_SET_ROOM_DATA_EXTERNAL = 7

S_HELLO = 100
S_RESPONSE = 101
S_ROOM_EVENT = 102
S_ROOM_MESSAGE = 103

EV_CREATE_JOIN_ROOM = 0x0101
EV_JOIN_ROOM = 0x0102
EV_LEAVE_ROOM = 0x0103
EV_SEARCH_ROOM = 0x0106
EV_SEND_ROOM_MESSAGE = 0x0108
EV_SET_ROOM_DATA_EXTERNAL = 0x0004

ROOM_EVENT_MEMBER_JOINED = 0x1101
ROOM_EVENT_MEMBER_LEFT = 0x1102
ROOM_EVENT_ROOM_DESTROYED = 0x1104
ROOM_EVENT_OWNER_CHANGED = 0x1105

CAUSE_NONE = 0
CAUSE_LEAVE_ACTION = 1
CAUSE_MEMBER_DISAPPEARED = 5

FLAG_CLOSED = 0x40000000
FLAG_FULL = 0x20000000

ERR_ROOM_NOT_FOUND = 0x80550C25 - 0x100000000  # Signed, as the game sees it
ERR_ROOM_FULL = 0x80550C26 - 0x100000000

CAST_BROADCAST, CAST_UNICAST, CAST_MULTICAST, CAST_MULTICAST_TEAM = 1, 2, 3, 4


class Reader:
    def __init__(self, data):
        self.d = data
        self.o = 0

    def take(self, fmt):
        v = struct.unpack_from("<" + fmt, self.d, self.o)
        self.o += struct.calcsize("<" + fmt)
        return v[0] if len(v) == 1 else v

    def u8(self): return self.take("B")
    def u16(self): return self.take("H")
    def u32(self): return self.take("I")
    def i32(self): return self.take("i")
    def u64(self): return self.take("Q")

    def bytes(self):
        n = self.u32()
        v = self.d[self.o:self.o + n]
        if len(v) != n:
            raise ValueError("short bytes")
        self.o += n
        return bytes(v)

    def str(self): return self.bytes().decode("utf-8", "replace")

    def int_attrs(self): return [(self.u16(), self.u32()) for _ in range(self.u16())]
    def bin_attrs(self): return [(self.u16(), self.bytes()) for _ in range(self.u16())]


class Writer:
    def __init__(self):
        self.b = bytearray()

    def put(self, fmt, *v):
        self.b += struct.pack("<" + fmt, *v)
        return self

    def u8(self, v): return self.put("B", v)
    def u16(self, v): return self.put("H", v)
    def u32(self, v): return self.put("I", v)
    def i32(self, v): return self.put("i", v)
    def u64(self, v): return self.put("Q", v)

    def bytes(self, v):
        self.u32(len(v))
        self.b += v
        return self

    def str(self, s): return self.bytes(s.encode("utf-8"))

    def int_attrs(self, attrs):
        self.u16(len(attrs))
        for i, n in attrs:
            self.u16(i).u32(n)
        return self

    def bin_attrs(self, attrs):
        self.u16(len(attrs))
        for i, d in attrs:
            self.u16(i).bytes(d)
        return self


def text_of(data):
    return "".join(chr(c) if 0x20 <= c < 0x7F else "." for c in data)


class Member:
    def __init__(self, client, member_id, team, bin_attrs):
        self.client = client
        self.id = member_id
        self.team = team
        self.bin = bin_attrs
        self.join_date = int(time.time() * 1_000_000)

    def write(self, w):
        w.u16(self.id).str(self.client.npid).u64(self.join_date).u8(self.team).u32(0).bin_attrs(self.bin)


class Room:
    def __init__(self, room_id, world_id, lobby_id, max_slot, flag_attr, sint, sbin, bin_ext, bin_int):
        self.id = room_id
        self.world_id = world_id
        self.lobby_id = lobby_id
        self.max_slot = max_slot
        self.flag_attr = flag_attr
        self.sint = sint
        self.sbin = sbin
        self.bin_ext = bin_ext
        self.bin_int = bin_int
        self.members = {}  # member id -> Member, in join order
        self.owner_id = 0
        self.ids = itertools.count(1)

    def flags(self):
        f = self.flag_attr
        if len(self.members) >= self.max_slot:
            f |= FLAG_FULL
        return f

    def owner(self):
        return self.members.get(self.owner_id)

    def write_internal(self, w, me_id):
        w.u64(self.id).u32(self.world_id).u64(self.lobby_id).u16(self.max_slot).u32(self.flags())
        w.u16(self.owner_id).u16(me_id).u16(len(self.members))
        for m in self.members.values():
            m.write(w)
        w.bin_attrs(self.bin_int)

    def write_external(self, w):
        owner = self.owner()
        w.u64(self.id).u32(self.world_id).u64(self.lobby_id).u16(self.max_slot).u16(len(self.members)).u32(self.flags())
        w.str(owner.client.npid if owner else "")
        w.int_attrs(self.sint).bin_attrs(self.sbin).bin_attrs(self.bin_ext)

    def describe(self):
        return {
            "room": hex(self.id),
            "max": self.max_slot,
            "owner": self.owner_id,
            "members": {m.id: m.client.npid for m in self.members.values()},
            "sint": self.sint,
        }


class Client:
    def __init__(self, server, reader, writer):
        self.server = server
        self.reader = reader
        self.writer = writer
        self.peer = "%s:%d" % writer.get_extra_info("peername")[:2]
        self.npid = "?"
        self.room = None
        self.member_id = 0

    def send(self, mtype, w, what):
        payload = bytes(w.b)
        self.writer.write(struct.pack("<IB", len(payload) + 1, mtype) + payload)
        self.server.log("out", self, what)


def matches_int(op, value, want):
    return {
        1: value == want,
        2: value != want,
        3: value < want,
        4: value <= want,
        5: value > want,
        6: value >= want,
    }.get(op, False)


class Server:
    def __init__(self, log_path, verbose):
        self.rooms = {}
        self.clients = set()
        self.room_ids = itertools.count(0x1000000000000001)
        self.log_file = open(log_path, "a", encoding="utf-8") if log_path else None
        self.verbose = verbose

    def log(self, direction, client, what):
        entry = {"t": round(time.time(), 3), "dir": direction, "peer": client.peer if client else None, "npid": client.npid if client else None}
        entry.update(what)
        line = json.dumps(entry, ensure_ascii=False)
        if self.log_file:
            self.log_file.write(line + "\n")
            self.log_file.flush()
        if self.verbose or what.get("op") not in ("SendRoomMessage", "RoomMessage", "Response"):
            print(line, flush=True)
        elif what.get("op") == "RoomMessage" and direction == "out":
            print("[msg] %s -> %s: %s" % (what.get("from"), client.npid, what.get("text")), flush=True)

    # --- responses -----------------------------------------------------------------------------

    def respond(self, client, req_id, event, error=0, body=None, what=None):
        w = Writer().u32(req_id).u16(event).i32(error)
        if body:
            body(w)
        info = {"op": "Response", "req": req_id, "event": hex(event), "error": hex(error & 0xFFFFFFFF)}
        if what:
            info.update(what)
        client.send(S_RESPONSE, w, info)

    def room_event(self, client, room, event, cause, body=None, what=None):
        w = Writer().u64(room.id).u16(event).u8(cause)
        if body:
            body(w)
        info = {"op": "RoomEvent", "room": hex(room.id), "event": hex(event), "cause": cause}
        if what:
            info.update(what)
        client.send(S_ROOM_EVENT, w, info)

    # --- room membership -----------------------------------------------------------------------

    def add_member(self, room, client, team, bin_attrs):
        member = Member(client, next(room.ids), team, bin_attrs)
        room.members[member.id] = member
        if not room.owner_id:
            room.owner_id = member.id
        client.room = room
        client.member_id = member.id
        return member

    def remove_member(self, client, cause):
        room = client.room
        if not room:
            return
        member = room.members.pop(client.member_id, None)
        client.room = None
        client.member_id = 0
        if not member:
            return
        if not room.members:
            self.rooms.pop(room.id, None)
            print("[room] %s destroyed (empty)" % hex(room.id), flush=True)
            return
        for other in room.members.values():
            self.room_event(other.client, room, ROOM_EVENT_MEMBER_LEFT, cause, member.write,
                            {"member": member.id, "who": client.npid})
        if room.owner_id == member.id:
            prev, room.owner_id = room.owner_id, next(iter(room.members))
            for other in room.members.values():
                self.room_event(other.client, room, ROOM_EVENT_OWNER_CHANGED, cause,
                                lambda w, p=prev, n=room.owner_id: w.u16(p).u16(n), {"prev": prev, "new": room.owner_id})

    # --- requests ------------------------------------------------------------------------------

    def on_hello(self, client, r):
        client.npid = r.str()
        version = r.u32()
        self.log("in", client, {"op": "Hello", "version": version})
        client.send(S_HELLO, Writer().str("vita-np-server; %d rooms" % len(self.rooms)), {"op": "Hello"})

    def on_create_join_room(self, client, r):
        req = r.u32()
        world, lobby, max_slot, flag = r.u32(), r.u64(), r.u16(), r.u32()
        sint, sbin, bin_ext, bin_int, mbin = r.int_attrs(), r.bin_attrs(), r.bin_attrs(), r.bin_attrs(), r.bin_attrs()
        team = r.u8()
        self.log("in", client, {"op": "CreateJoinRoom", "req": req, "world": world, "lobby": lobby, "maxSlot": max_slot,
                                "flag": hex(flag), "sint": sint, "sbin": len(sbin), "bin": len(bin_ext), "ibin": len(bin_int),
                                "mbin": [(i, d.hex()) for i, d in mbin], "team": team})
        if client.room:
            self.remove_member(client, CAUSE_LEAVE_ACTION)
        room = Room(next(self.room_ids), world, lobby, max(1, max_slot), flag, sint, sbin, bin_ext, bin_int)
        self.rooms[room.id] = room
        member = self.add_member(room, client, team, mbin)
        print("[room] %s created by %s %s" % (hex(room.id), client.npid, sint), flush=True)
        self.respond(client, req, EV_CREATE_JOIN_ROOM, 0, lambda w: room.write_internal(w, member.id), room.describe())

    def on_search_room(self, client, r):
        req, option, world, lobby = r.u32(), r.i32(), r.u32(), r.u64()
        start, count, flag_filter, flag_attr = r.u32(), r.u32(), r.u32(), r.u32()
        int_filters = [(r.u8(), r.u16(), r.u32()) for _ in range(r.u16())]
        bin_filters = [(r.u8(), r.u16(), r.bytes()) for _ in range(r.u16())]
        attr_ids = [r.u16() for _ in range(r.u16())]
        self.log("in", client, {"op": "SearchRoom", "req": req, "option": hex(option), "world": world, "lobby": lobby,
                                "range": [start, count], "flagFilter": hex(flag_filter), "flagAttr": hex(flag_attr),
                                "intFilters": int_filters, "binFilters": [(o, i, d.hex()) for o, i, d in bin_filters],
                                "attrIds": attr_ids})
        found = []
        for room in self.rooms.values():
            if world and room.world_id != world:
                continue
            if client.room is room:
                continue
            if (room.flags() & flag_filter) != (flag_attr & flag_filter):
                continue
            sint = dict(room.sint)
            if not all(i in sint and matches_int(op, sint[i], n) for op, i, n in int_filters):
                continue
            sbin = dict(room.sbin)
            if not all(i in sbin and (sbin[i] == d) == (op == 1) for op, i, d in bin_filters):
                continue
            found.append(room)
        if option & 0x10:  # Random order
            random.shuffle(found)
        first = max(start, 1) - 1
        page = found[first:first + (count or 20)]

        def body(w):
            w.u32(start).u32(len(found)).u16(len(page))
            for room in page:
                room.write_external(w)

        self.respond(client, req, EV_SEARCH_ROOM, 0, body, {"total": len(found), "rooms": [hex(x.id) for x in page]})

    def on_join_room(self, client, r):
        req, room_id = r.u32(), r.u64()
        mbin = r.bin_attrs()
        team = r.u8()
        self.log("in", client, {"op": "JoinRoom", "req": req, "room": hex(room_id), "mbin": [(i, d.hex()) for i, d in mbin], "team": team})
        room = self.rooms.get(room_id)
        if not room:
            self.respond(client, req, EV_JOIN_ROOM, ERR_ROOM_NOT_FOUND, what={"why": "no such room"})
            return
        if len(room.members) >= room.max_slot or room.flags() & FLAG_CLOSED:
            self.respond(client, req, EV_JOIN_ROOM, ERR_ROOM_FULL, what={"why": "full or closed"})
            return
        if client.room:
            self.remove_member(client, CAUSE_LEAVE_ACTION)
        member = self.add_member(room, client, team, mbin)
        print("[room] %s joined by %s (member %d), members now %s" % (hex(room.id), client.npid, member.id,
                                                                     [m.client.npid for m in room.members.values()]), flush=True)
        self.respond(client, req, EV_JOIN_ROOM, 0, lambda w: room.write_internal(w, member.id), room.describe())
        for other in room.members.values():
            if other is not member:
                self.room_event(other.client, room, ROOM_EVENT_MEMBER_JOINED, CAUSE_NONE, member.write,
                                {"member": member.id, "who": client.npid})

    def on_leave_room(self, client, r):
        req, room_id = r.u32(), r.u64()
        self.log("in", client, {"op": "LeaveRoom", "req": req, "room": hex(room_id)})
        if client.room and client.room.id == room_id:
            print("[room] %s left by %s" % (hex(room_id), client.npid), flush=True)
            self.remove_member(client, CAUSE_LEAVE_ACTION)
        self.respond(client, req, EV_LEAVE_ROOM, 0, lambda w: w.u64(room_id))

    def on_send_room_message(self, client, r):
        req, room_id, cast = r.u32(), r.u64(), r.u8()
        dst = [r.u16() for _ in range(r.u16())]
        msg = r.bytes()
        text = text_of(msg)
        self.log("in", client, {"op": "SendRoomMessage", "req": req, "room": hex(room_id), "cast": cast, "dst": dst,
                                "len": len(msg), "text": text, "hex": msg.hex()})
        room = client.room
        if not room or room.id != room_id:
            self.respond(client, req, EV_SEND_ROOM_MESSAGE, ERR_ROOM_NOT_FOUND, what={"why": "not in room"})
            return
        targets = []
        for m in room.members.values():
            if m.client is client:
                continue
            if cast == CAST_BROADCAST or (cast in (CAST_UNICAST, CAST_MULTICAST) and m.id in dst):
                targets.append(m)
        self.respond(client, req, EV_SEND_ROOM_MESSAGE, 0)
        for m in targets:
            w = Writer().u64(room.id).u16(client.member_id).str(client.npid).u8(cast).bytes(msg)
            m.client.send(S_ROOM_MESSAGE, w, {"op": "RoomMessage", "room": hex(room.id), "from": client.npid,
                                              "src": client.member_id, "text": text})

    def on_set_room_data_external(self, client, r):
        req, room_id = r.u32(), r.u64()
        sint, sbin, bin_ext = r.int_attrs(), r.bin_attrs(), r.bin_attrs()
        self.log("in", client, {"op": "SetRoomDataExternal", "req": req, "room": hex(room_id), "sint": sint})
        room = self.rooms.get(room_id)
        if room:
            merged = dict(room.sint)
            merged.update(dict(sint))
            room.sint = sorted(merged.items())
            merged = dict(room.sbin)
            merged.update(dict(sbin))
            room.sbin = sorted(merged.items())
            merged = dict(room.bin_ext)
            merged.update(dict(bin_ext))
            room.bin_ext = sorted(merged.items())
        self.respond(client, req, EV_SET_ROOM_DATA_EXTERNAL, 0 if room else ERR_ROOM_NOT_FOUND)

    HANDLERS = {
        C_HELLO: on_hello,
        C_CREATE_JOIN_ROOM: on_create_join_room,
        C_SEARCH_ROOM: on_search_room,
        C_JOIN_ROOM: on_join_room,
        C_LEAVE_ROOM: on_leave_room,
        C_SEND_ROOM_MESSAGE: on_send_room_message,
        C_SET_ROOM_DATA_EXTERNAL: on_set_room_data_external,
    }

    async def handle(self, reader, writer):
        client = Client(self, reader, writer)
        self.clients.add(client)
        print("[conn] %s connected" % client.peer, flush=True)
        try:
            while True:
                head = await reader.readexactly(4)
                (length,) = struct.unpack("<I", head)
                if not 0 < length <= 16 << 20:
                    raise ValueError("bad frame length %d" % length)
                frame = await reader.readexactly(length)
                handler = self.HANDLERS.get(frame[0])
                if not handler:
                    self.log("in", client, {"op": "Unknown", "type": frame[0], "hex": frame[1:].hex()})
                    continue
                try:
                    handler(self, client, Reader(frame[1:]))
                except (struct.error, ValueError) as e:
                    self.log("in", client, {"op": "Malformed", "type": frame[0], "error": str(e), "hex": frame[1:].hex()})
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        except Exception as e:  # Keep serving the others
            print("[conn] %s error: %r" % (client.peer, e), flush=True)
        finally:
            print("[conn] %s (%s) disconnected" % (client.peer, client.npid), flush=True)
            self.remove_member(client, CAUSE_MEMBER_DISAPPEARED)
            self.clients.discard(client)
            writer.close()


async def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=31313)
    ap.add_argument("--log", default="np_traffic.jsonl", help="JSONL capture of every frame ('' for none)")
    ap.add_argument("-v", "--verbose", action="store_true", help="print every frame, room messages included")
    args = ap.parse_args()
    server = Server(args.log, args.verbose)
    srv = await asyncio.start_server(server.handle, args.host, args.port)
    print("vita-np-server on %s:%d, capture -> %s" % (args.host, args.port, args.log or "(none)"), flush=True)
    async with srv:
        await srv.serve_forever()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        sys.exit(0)
