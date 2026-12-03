# NP Matching2 as a retail game uses it: Uncharted: Fight for Fortune (PCSA00088 v1.01)

These notes are what the Vita3K Matching2 module and this server were built against. Most of it is
about the Vita's Matching2 API itself (structure layouts, callback signatures, event codes), so it
applies to other games too; the game-specific parts are the matchmaking flow (§7) and the
attribute it searches on (0x4C, the rank).

One finding matters for any implementation: the room event and room message callbacks take **no
error code** (§2), unlike the old RPCS3 PSP2 header that is the usual reference.

Source: the game's executable, decrypted in Vita3K's guest memory (VA 0x81000000, Thumb-2), static
analysis with capstone. All offsets are bytes, 32-bit ARM little-endian. "VERIFIED" = read directly
from the game's code. A live two-console match through this server confirmed the whole flow.

## 1. Matching2 imports (complete list — only these 17 are imported)

| stub | function |
|---|---|
| 0x814bb088 | sceNpMatching2Init |
| 0x814bafc8 | sceNpMatching2Term |
| 0x814bb038 | sceNpMatching2CreateContext |
| 0x814bafe8 | sceNpMatching2DestroyContext |
| 0x814bb0b8 | sceNpMatching2RegisterContextCallback |
| 0x814bb098 | sceNpMatching2SetDefaultRequestOptParam |
| 0x814bb0a8 | sceNpMatching2RegisterRoomEventCallback |
| 0x814bb0c8 | sceNpMatching2RegisterRoomMessageCallback |
| 0x814bb048 | sceNpMatching2ContextStart |
| 0x814baff8 | sceNpMatching2ContextStop |
| 0x814bb008 | sceNpMatching2GetServerLocal |
| 0x814bb058 | sceNpMatching2GetWorldInfoList |
| 0x814bb028 | sceNpMatching2CreateJoinRoom |
| 0x814bb078 | sceNpMatching2SearchRoom |
| 0x814bafd8 | sceNpMatching2JoinRoom |
| 0x814bb068 | sceNpMatching2LeaveRoom |
| 0x814bb018 | sceNpMatching2SendRoomMessage |

NOT used: signaling, lobbies, Get/SetRoomData*, Get/SetRoomMemberData*, GrantRoomOwner, Kickout, SendRoomChatMessage, GetRoomMemberIdListLocal.
Other NP imports of note: sceNpManagerGetNpId, sceNpCheckCallback, sceNpTrophyUnlockTrophy,
sceNpScoreRecordScore / GetRankingByRange / GetRankingByNpId, sceNpBasicSendInGameDataMessage.

## 2. Callback signatures (VERIFIED from thunks / handlers)

```
ContextCallback (u16 ctxId, u16 event, u8 eventCause, s32 errorCode, void *arg)              // thunk 0x810915c0
RequestCallback (u16 ctxId, u32 reqId, u16 event, s32 errorCode, const void *data, void *arg) // 0x810915e2 etc.
RoomEventCallback(u16 ctxId, u64 roomId, u16 event, const void *data, void *arg)             // thunk 0x810920e4 — NO errorCode
RoomMessageCallback(u16 ctxId, u64 roomId, u16 srcMemberId, u16 event, const void *data, void *arg) // 0x810920fe — NO errorCode
```
AAPCS: u64 roomId goes in r2:r3 (r1 unused); remaining args on the stack.
=> The old RPCS3 PSP2 header (errorCode in room event / room message callbacks) is WRONG for these two.

Other call signatures observed:
- `CreateContext(const SceNpId *npId, NULL commId, NULL passphrase, u16 *ctxId)`
- `RegisterContextCallback(cb, arg)` (no ctxId)
- `SetDefaultRequestOptParam(ctxId, const RequestOptParam*)` with {cbFunc=0x810915e3 DoRequestCallback, arg=this, timeout=0, appReqId=0}
- `RegisterRoomEventCallback(ctxId, 0x810920e5, this)`, `RegisterRoomMessageCallback(ctxId, 0x810920ff, this)`
- `ContextStart(u16 ctxId, u64 timeout)` — timeout in r2:r3 = 20,000,000 (µs)
- `ContextStop(ctxId)`, `DestroyContext(ctxId)`
- `GetServerLocal(ctxId, SceNpMatching2Server *out)` — out = {u16 serverId @0, u8 status @2}; game uses serverId only
- requests: `Fn(ctxId, const Req*, const RequestOptParam* /*or NULL=default*/, u32 *reqId)`

RequestOptParam {cbFunc@0, cbFuncArg@4, timeout u32@8, appReqId u16@12} (16 bytes) — VERIFIED.

## 3. Context state machine (LobbyMgrVita, state at this+0x160, ctxId at this+0xd8)

- Update(): state 4 & no ctx → CreateContext + registrations, state=1, ContextStart. state 0 → state=1, ContextStart (retry).
- ContextCallback:
  - 0x6F01 StartOver → state=3, ContextStop.
  - 0x6F02 Start(ed) → (only if state==1) state=2; GetServerLocal(&this->server@0xda); then
    GetWorldInfoList({u16 serverId}, opt{cb=0x81092207, arg=this}, &reqId@0xe4).
  - 0x6F03 Stop → if state==3: state=4, DestroyContext, ctxId=0; if state==0: ContextStart again.
- IsReady() (vtable+0x20, 0x810912d0) = NetworkMgr online && ctxId!=0 && state==2. Checked before every room request.

## 4. Requests sent (VERIFIED field fills)

### GetWorldInfoList (0x8109158c)
req {u16 serverId @0} = serverId from GetServerLocal. Per-request cb = 0x81092206 (DoGetWorldInfoList).

### SearchRoom (builder 0x81091014; called with u32 roomrank)
Request 56 bytes — matches candidate layout:
- option @0 = 0x10 (SEARCH_ROOM_OPTION_RANDOM)
- worldId @4 = this+0xe0 (from world list)
- lobbyId @8 = 0
- rangeFilter {startIndex @16 = 0, max @20 = 5}
- flagFilter @24 = 0x60000000 (CLOSED|FULL), flagAttr @28 = 0  → "not closed and not full"
- intFilter @32 → 1 filter, intFilterNum @36 = 1:
  IntSearchFilter {searchOperator u8 @0 = 1 (EQ), attr {id u16 @4 = 0x004C, num u32 @8 = roomrank}} (12 bytes)
- binFilter/attrId = NULL/0
- opt {cb = 0x81092925 → DoSearchRoomCallback 0x8109249c, arg=this}

### CreateJoinRoom (builder 0x81090e4e)
Request 112 bytes (zeroed 0x50..0xbf) — matches candidate layout:
- worldId @0 = this+0xe0; lobbyId @8 = 0
- maxSlot u32 @16 = this+0x90 = **2** (LobbyMgrBase ctor 0x8107edb0)
- flagAttr @20 = 0
- roomSearchableIntAttrExternal @32 → IntAttr {id u16 @0 = 0x004C, num u32 @4 = roomrank} (8 bytes), num @36 = 1
- allowedUser @72 / num @76, blockedUser @80 / num @84: from std::vector<SceNpId> (stride 36, magic /36 VERIFIED); empty in the normal matchmaking path
- everything else 0 (no password, groups, bin attrs, sigOptParam @104 = NULL)
- opt {cb = 0x8109247f → DoCreateJoinRoomCallback 0x810922c8, arg=this}

### JoinRoom (builder 0x8109110c)
Request 56 bytes: roomId u64 @0 = candidate roomId, all else 0. opt {cb = 0x81092a8f → DoJoinRoomCallback 0x81092942, arg=this}.

### LeaveRoom (0x810911f8)
Request 32 bytes: roomId u64 @0, optData zero. optParam = NULL → default DoRequestCallback (handles event 0x103 → posts withdraw event).
If called with flag byte==0 while a create is in flight, sets this+0xb8=4 so the CreateJoinRoom callback immediately leaves the new room.

### SendRoomMessage (0x8109125a)
Request 32 bytes — matches candidate layout:
- roomId u64 @0
- castType u8 @8 = 1 BROADCAST, or 3 MULTICAST if a member-id vector is given
- dst @12: multicast {u16 *memberId @12, u32 memberIdNum @16}
- msg ptr @20 = std::string data, msgLen u32 @24 = std::string length (NO trailing NUL counted)
- option s32 @28 = 1 (WITH_NPID)
- optParam = NULL (default cb; 0x108 response is ignored)

## 5. Responses / events read (VERIFIED offsets)

- GetWorldInfoList response {World *world @0, u32 worldNum @4}: requires errorCode>=0, data!=NULL, worldNum!=0;
  stores world->worldId (**World+4**, i.e. World has `next` @0) into this+0xe0.
- CreateJoinRoom (event 0x101) / JoinRoom (event 0x102) response {RoomDataInternal *rdi @0}:
  - rdi+0x10 roomId (u64)  → candidate @16 ✔
  - rdi+0x30 memberList.members (linked list) → candidate @48 ✔
  - members walked via `next` @0; per member: npId copied from **member+4 (36 bytes)**, memberId = **u16 member+0x30 (48)** ✔
  - memberList.me / owner, maxSlot, flags, etc. are NOT read.
  - After create: if member count > 1 also posts member_joined.
  - JoinRoom with data==NULL (error) → posts join_completed with roomId 0 (→ game tries next candidate / creates).
- SearchRoom (event 0x106) response: reads only **roomDataExternal ptr @12**; per room only **roomId @24 (0x18)** and `next` @0 ✔.
  range/curMemberNum/owner are NOT read. Owner ptr may be NULL (no WITH_NPID option).
- RoomEvent:
  - 0x1101 MemberJoined: data = RoomMemberUpdateInfo; reads **[data+0] → RoomMemberDataInternal*** (npId @4, memberId @48) → member_joined.
  - 0x1102 MemberLeft: same struct → member removed → member_withdrawn.
  - 0x1104 RoomDestroyed: data only null-checked → clears members, posts withdraw/destroyed event.
  - 0x1105 OwnerChanged: ignored. Others ignored. data must be non-NULL for every event (else error 9).
- RoomMessage: only event **0x2102** (Message) handled; data = RoomMessageInfo:
  - **srcMember ptr @8** (SceNpId*, 36 bytes copied, NOT null-checked → must be valid)
  - **msg ptr @12** treated as a **NUL-terminated C string**; **msgLen @16 is NOT read**
  - filtered/castType/dst not read.

## 6. Layout comparison vs. candidate (old RPCS3 PSP2 header)

Confirmed by code: World.worldId@4 (next@0), RoomDataInternal.roomId@16 / memberList.members@48, RoomMemberDataInternal
next@0 / npId@4 (36B) / memberId@48, RoomDataExternal next@0 / roomId@24, SearchRoomResponse.roomDataExternal@12,
RoomMemberUpdateInfo.roomMemberDataInternal@0, RoomMessageInfo.srcMember@8 / msg@12, SendRoomMessageRequest (all fields),
SearchRoomRequest (all fields, size 56), CreateJoinRoomRequest (fields used, size 112), JoinRoomRequest size 56,
LeaveRoomRequest size 32, IntAttr 8B, IntSearchFilter 12B, RequestOptParam 16B.
Mismatches: only the callback signatures (room event / room message have no errorCode).
Not exercised by the game (unverifiable here): joinDate, teamId, natType, flagAttr, bin attrs, RoomDataExternal fields other than roomId.

## 7. Game-level matchmaking flow (LobbyMgrBase, 0x8107ec00–0x8107f900)

1. AS3 bridge handler (0x810080b6) reads field `"roomrank"` from the Scaleform event and calls LobbyMgr acquire (vtable+8) with it.
2. Acquire → SearchRoom(attr 0x4C == roomrank, random, max 5, not closed/full).
3. search_completed (0x8107effa): room-id list copied to this+0xcc..0xd4; then 0x8107eebc:
   - list non-empty → pop first roomId → JoinRoom(roomId) (waits join_completed; failure → next candidate)
   - list empty → CreateJoinRoom(maxSlot 2, attr 0x4C = roomrank [this+0xbc]) (waits create_completed, then member_joined)
4. Match starts when the room has 2 members (creator: on MemberJoined 0x1101; joiner: JoinRoom response with 2 members).
5. Host is not chosen at the Matching2 layer (owner field never read); C++ passes memberIds + npIds up to AS3.
   Safe server behaviour: creator = memberId 1 / owner, joiner = memberId 2.
6. Gameplay sync = SendRoomMessage text strings (std::string, broadcast, option WITH_NPID) relayed by the server;
   receiver gets them as C strings. Payload format is built in ActionScript (not in the eboot) — not determined statically.

## 8. Implementation requirements derived from the above

- Dispatch callbacks with the exact signatures in §2 (u64 roomId in r2:r3).
- Context: after ContextStart, deliver ContextCallback(ctxId, 0x6F02, cause, 0, arg).
- GetServerLocal must succeed and fill serverId; GetWorldInfoList must return ≥1 World (worldId at +4).
- SearchRoom: return rooms matching attr 0x4C == value, not full; only roomId+next needed.
- Create/Join: RoomDataInternal with roomId@16 and members list (npId@4, memberId@48); next-linked.
- Room events: MemberJoined/MemberLeft with RoomMemberUpdateInfo{member*@0}; RoomDestroyed with non-NULL data.
- Room messages: event 0x2102, RoomMessageInfo with valid srcMember npId and NUL-terminated msg (append '\0'), msgLen set too.
- Sender's msgLen excludes NUL → server must append the terminator when writing into the receiver's guest buffer.
- Don't echo broadcasts back to the sender (real server semantics; unverified whether the game tolerates echo).
