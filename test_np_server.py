#!/usr/bin/env python3
"""Smoke test for np_server.py: two fake consoles do FfF's matchmaking (docs/matching2-notes.md).

A searches (nothing), creates a 2-slot room with int attr 0x4C = rank; B searches, finds it and
joins; A gets MemberJoined; both exchange broadcast room messages; B leaves; A gets MemberLeft.
Run with the server already listening: python test_np_server.py [port]
"""

import asyncio
import struct
import sys

sys.path.insert(0, __import__("os").path.dirname(__file__))
from np_server import Reader, Writer  # noqa: E402

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 31313


class Console:
    def __init__(self, name):
        self.name = name
        self.req = 0

    async def connect(self):
        self.r, self.w = await asyncio.open_connection("127.0.0.1", PORT)
        self.send(1, Writer().str(self.name).u32(1))
        t, _ = await self.recv()
        assert t == 100, t

    def send(self, mtype, w):
        self.w.write(struct.pack("<IB", len(w.b) + 1, mtype) + bytes(w.b))

    async def recv(self):
        (n,) = struct.unpack("<I", await asyncio.wait_for(self.r.readexactly(4), 3))
        f = await self.r.readexactly(n)
        return f[0], Reader(f[1:])

    def next_req(self):
        self.req += 1
        return self.req

    async def response(self, event):
        t, r = await self.recv()
        assert t == 101, ("expected response", t)
        req, ev, err = r.u32(), r.u16(), r.i32()
        assert ev == event, (hex(ev), hex(event))
        return err, r

    async def search(self, rank):
        w = Writer().u32(self.next_req()).i32(0x10).u32(1).u64(0).u32(0).u32(5).u32(0x60000000).u32(0)
        w.u16(1).u8(1).u16(0x4C).u32(rank).u16(0).u16(0)
        self.send(3, w)
        err, r = await self.response(0x0106)
        assert err == 0
        start, total, n = r.u32(), r.u32(), r.u16()
        rooms = []
        for _ in range(n):
            room_id, world, lobby, max_slot, cur, flag = r.u64(), r.u32(), r.u64(), r.u16(), r.u16(), r.u32()
            owner = r.str()
            sint, sbin, bins = r.int_attrs(), r.bin_attrs(), r.bin_attrs()
            rooms.append((room_id, owner, cur, max_slot, sint))
        return rooms

    def read_room_internal(self, r):
        room_id, world, lobby, max_slot, flag, owner, me, n = r.u64(), r.u32(), r.u64(), r.u16(), r.u32(), r.u16(), r.u16(), r.u16()
        members = []
        for _ in range(n):
            mid, npid, jd, team, mflag = r.u16(), r.str(), r.u64(), r.u8(), r.u32()
            r.bin_attrs()
            members.append((mid, npid))
        r.bin_attrs()
        return room_id, owner, me, members

    async def create(self, rank):
        w = Writer().u32(self.next_req()).u32(1).u64(0).u16(2).u32(0)
        w.int_attrs([(0x4C, rank)]).bin_attrs([]).bin_attrs([]).bin_attrs([]).bin_attrs([]).u8(0)
        self.send(2, w)
        err, r = await self.response(0x0101)
        assert err == 0
        return self.read_room_internal(r)

    async def join(self, room_id):
        self.send(4, Writer().u32(self.next_req()).u64(room_id).bin_attrs([]).u8(0))
        err, r = await self.response(0x0102)
        assert err == 0, hex(err & 0xFFFFFFFF)
        return self.read_room_internal(r)

    async def say(self, room_id, text):
        self.send(6, Writer().u32(self.next_req()).u64(room_id).u8(1).u16(0).bytes(text.encode()))
        err, _ = await self.response(0x0108)
        assert err == 0

    async def leave(self, room_id):
        self.send(5, Writer().u32(self.next_req()).u64(room_id))
        err, r = await self.response(0x0103)
        assert err == 0 and r.u64() == room_id


async def main():
    a, b = Console("PlayerA"), Console("PlayerB")
    await a.connect()
    await b.connect()

    assert await a.search(1) == []
    room_id, owner, me, members = await a.create(1)
    assert me == 1 and owner == 1 and members == [(1, "PlayerA")], members
    print("A created", hex(room_id))

    assert await b.search(2) == [], "rank filter"
    rooms = await b.search(1)
    assert len(rooms) == 1 and rooms[0][0] == room_id and rooms[0][1] == "PlayerA", rooms
    room_id2, owner, me, members = await b.join(room_id)
    assert room_id2 == room_id and me == 2 and members == [(1, "PlayerA"), (2, "PlayerB")], members
    print("B joined, members", members)

    t, r = await a.recv()
    assert t == 102
    rid, ev, cause = r.u64(), r.u16(), r.u8()
    mid, npid = r.u16(), r.str()
    assert (rid, ev, mid, npid) == (room_id, 0x1101, 2, "PlayerB"), (hex(ev), mid, npid)
    print("A got MemberJoined", npid)

    c = Console("PlayerC")
    await c.connect()
    assert await c.search(1) == [], "full room must not be listed"

    await b.say(room_id, "hello from B")
    t, r = await a.recv()
    assert t == 103
    rid, src, src_npid, cast, msg = r.u64(), r.u16(), r.str(), r.u8(), r.bytes()
    assert (src, src_npid, cast, msg) == (2, "PlayerB", 1, b"hello from B"), (src, src_npid, msg)
    await a.say(room_id, "hi B")
    t, r = await b.recv()
    assert t == 103 and r.u64() == room_id and r.u16() == 1
    print("messages relayed both ways")

    await b.leave(room_id)
    t, r = await a.recv()
    assert t == 102 and r.u64() == room_id and r.u16() == 0x1102
    print("A got MemberLeft")

    b.w.close()
    a.w.close()
    c.w.close()
    print("SMOKE TEST PASSED")


asyncio.run(main())
