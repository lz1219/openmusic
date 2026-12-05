import { randomUUID } from 'node:crypto';
import { stdin } from 'node:process';
import { setTimeout as delay } from 'node:timers/promises';
import { pathToFileURL } from 'node:url';
import { Fetch, NodeWebSocket, io } from 'socket.io-client';

const ACK_MS = 5_000;
const QUIET_MS = 400;
const GRACE_MS = 30_000;
const ROOM_EVENTS = new Set(['room_update', 'queue_snapshot', 'presence_update', 'playback_state', 'chat_message']);

const USAGE = `用法  node server/scripts/smokeRoomRealtime.mjs http://127.0.0.1:端口 websocket|polling
PowerShell 示例  Get-Content -Raw '隔离输入.json' | node server/scripts/smokeRoomRealtime.mjs http://127.0.0.1:3000 websocket

每种传输各用一个新房间。启动已有 Node 隔离站点时绑定 HOST=127.0.0.1，
独立 Redis、数据目录、站点配置及合成媒体响应。用合成房主创建带密码的共听房间，
预置一首时长至少 180 秒的暂停曲目及固定位置，清空队列。允许成员点歌和聊天，
关闭成员调进度、房间 AI 及漫游，启用入房聊天历史。
可用 POST /api/rooms 的 quickPlayback 初始化曲目、位置与暂停状态。
夹具只经 stdin 接收 JSON（以下为字段示意）。cookie 是完整请求 Cookie 头，
每次握手需同一账号会话的一份新 SOCKET /socket.io 设备证明，签发后立即执行。
{
  "isolated": true,
  "roomId": "ABC123", "password": "合成房间密码", "positionSec": 12,
  "initialSong": { "source": "netease", "id": "10001" },
  "songs": [
    { "source": "netease", "id": "10002", "name": "点歌", "artist": "合成歌手" },
    { "source": "netease", "id": "10003", "name": "宽限内", "artist": "合成歌手" },
    { "source": "netease", "id": "10004", "name": "宽限外", "artist": "合成歌手" },
    { "source": "netease", "id": "10005", "name": "拒绝点歌", "artist": "合成歌手" }
  ],
  "owner": { "cookie": "…", "proofs": ["…"] },
  "member": { "cookie": "…", "proofs": ["首次…", "宽限内重连…", "宽限外重连…"] }
}

可导入 runRoomRealtimeSmoke({ origin, transport, fixture, createSocket }) 复用断言。
createSocket({ origin, transport, role, attempt }) 同步返回未连接的 Socket.IO 客户端，
使用指定回环地址和传输，关闭自动重连，握手时带 presenceUpdates: true。
role 为 owner、member 或 anonymous，attempt 从 0 开始。调用方负责隔离和握手材料。
夹具会写入测试房间。验证后由隔离环境的维护者清理或重置数据。
`;

class SmokeFailure extends Error {}

function check(condition, message) {
  if (!condition) throw new SmokeFailure(message);
}

function loopbackOrigin(value) {
  check(typeof value === 'string' && /^https?:\/\/(?:127\.0\.0\.1|\[::1\]):[0-9]{1,5}\/?$/.test(value),
    '站点地址必须是带端口的回环 HTTP(S) origin');
  try {
    const url = new URL(value);
    if (url.port !== '0') return url.origin;
  } catch {
    // 端口超出 URL 范围。
  }
  throw new SmokeFailure('站点端口无效');
}

// Node 默认的 XHR polling 会跟随部分重定向并重用 Cookie 头。
class LoopbackPolling extends Fetch {
  _fetch(data) {
    const headers = new Headers(this.opts.extraHeaders);
    if (data !== undefined) headers.set('content-type', 'text/plain;charset=UTF-8');
    return fetch(this.uri(), {
      method: data === undefined ? 'GET' : 'POST',
      body: data,
      headers,
      redirect: 'error',
      signal: AbortSignal.timeout(40_000),
    });
  }
}

function localSocketFactory(fixture) {
  for (const [role, count] of [['owner', 1], ['member', 3]]) {
    const account = fixture[role];
    check(typeof account?.cookie === 'string' && /^[\x20-\x7e]+$/.test(account.cookie)
      && Array.isArray(account.proofs) && account.proofs.length === count
      && new Set(account.proofs).size === count
      && account.proofs.every(proof => typeof proof === 'string' && /^[A-Za-z0-9_-]{1,2048}$/.test(proof)),
    `${role} 合成会话或设备证明无效`);
  }
  check(fixture.owner.cookie !== fixture.member.cookie, '房主与成员必须使用独立合成会话');
  return ({ origin, transport, role, attempt }) => {
    const account = role === 'anonymous' ? null : fixture[role];
    return io(origin, {
      autoConnect: false,
      forceNew: true,
      reconnection: false,
      upgrade: false,
      timeout: ACK_MS,
      transports: [transport === 'polling' ? LoopbackPolling : NodeWebSocket],
      extraHeaders: { Origin: origin, ...(account ? { Cookie: account.cookie } : {}) },
      auth: { presenceUpdates: true, ...(account ? { deviceProof: account.proofs[attempt] } : {}) },
    });
  };
}

function handshake(socket) {
  return new Promise((resolve) => {
    function finish(result) {
      clearTimeout(timer);
      socket.off('connect', connected);
      socket.off('connect_error', rejected);
      resolve(result);
    }
    const connected = () => finish({ connected: true });
    const rejected = error => finish({ connected: false, code: error?.data?.code });
    const timer = setTimeout(() => finish({ connected: false }), ACK_MS);
    socket.once('connect', connected);
    socket.once('connect_error', rejected);
    socket.connect();
  });
}

async function ack(socket, event, payload, expectedError) {
  check(socket.connected, `${event} 发起前连接已断开`);
  let result;
  try {
    result = await socket.timeout(ACK_MS).emitWithAck(event, payload);
  } catch {
    throw new SmokeFailure(`${event} 未收到 ACK`);
  }
  if (expectedError) {
    check(result?.success === false && result.error === expectedError, `${event} 未返回预期拒绝：${expectedError}`);
  } else {
    check(result?.success === true, `${event} 未返回成功 ACK`);
  }
  return result;
}

function matching(peer, event, predicate, since) {
  return peer.packets.slice(since).filter(packet => packet.event === event && predicate(packet.data));
}

async function receive(peer, event, predicate, since, timeout = ACK_MS) {
  const deadline = performance.now() + timeout;
  while (performance.now() < deadline) {
    check(peer.socket.connected, `${peer.role} 等待 ${event} 时断开`);
    const [packet] = matching(peer, event, predicate, since);
    if (packet) return packet.data;
    await delay(20);
  }
  throw new SmokeFailure(`${peer.role} 未收到预期的 ${event} 广播`);
}

const songKey = song => `${song?.source}:${song?.id}`;
const queueIds = room => room.queue.map(song => song.queueId);

function sameQueue(left, right) {
  return JSON.stringify(queueIds(left)) === JSON.stringify(queueIds(right));
}

function playbackDifference(previous, next) {
  if (next.version !== previous.version || next.trackId !== previous.trackId
    || next.status !== previous.status || next.playbackRate !== previous.playbackRate) {
    return '播放曲目、版本、状态或速率不一致';
  }
  const elapsed = next.serverNowMs - previous.serverNowMs;
  const expected = previous.positionSec + (previous.status === 'playing' ? elapsed * previous.playbackRate / 1000 : 0);
  return Math.abs(next.positionSec - expected) <= 0.35 ? null : '播放位置与服务端时钟不一致';
}

function samePlayback(previous, next) {
  const difference = playbackDifference(previous, next);
  check(!difference, difference);
}

export async function runRoomRealtimeSmoke({ origin, transport, fixture, createSocket }) {
  origin = loopbackOrigin(origin);
  check(transport === 'websocket' || transport === 'polling', '传输必须为 websocket 或 polling');
  check(fixture?.isolated === true && /^[A-Z0-9]{6}$/.test(fixture.roomId)
    && typeof fixture.password === 'string' && fixture.password.length > 0
    && Number.isFinite(fixture.positionSec) && fixture.positionSec >= 0 && fixture.positionSec <= 60
    && Array.isArray(fixture.songs) && fixture.songs.length === 4
    && [fixture.initialSong, ...fixture.songs].every(song => typeof song?.id === 'string'
      && song.id.length > 0 && typeof song.source === 'string' && song.source.length > 0)
    && fixture.songs.every(song => typeof song.name === 'string' && song.name.length > 0)
    && new Set([fixture.initialSong, ...fixture.songs].map(songKey)).size === 5,
  '需要新的隔离房间、0–60 秒内的暂停位置和五首互异的合成曲目');
  createSocket ??= localSocketFactory(fixture);

  const { roomId, password, positionSec, initialSong, songs } = fixture;
  const marker = `房间联调-${randomUUID()}`;
  const peers = [];
  const evidence = { transport, roomId, reconnects: [] };

  async function open(role, attempt = 0) {
    const socket = createSocket({ origin, transport, role, attempt });
    const peer = { role, socket, packets: [] };
    peers.push(peer);
    socket.onAny((event, data) => {
      if (ROOM_EVENTS.has(event)) peer.packets.push({ event, data });
    });
    const outcome = await handshake(socket);
    if (role === 'anonymous') {
      check(!outcome.connected && outcome.code === 'ACCOUNT_AUTH_REQUIRED', '缺会话握手未返回 ACCOUNT_AUTH_REQUIRED');
    } else {
      check(outcome.connected, `${role} 握手失败，请核对隔离会话、设备证明及站点配置`);
      check(socket.io.engine.transport.name === transport, `${role} 实际传输与要求不符`);
    }
    return peer;
  }

  function joinPayload(peer, options = {}) {
    return { roomId, password, nickname: `联调${peer.role}`, ...options };
  }

  async function join(peer, options) {
    const result = await ack(peer.socket, 'join_room', joinPayload(peer, options));
    const state = result.playbackState;
    check(result.room?.id === roomId && result.room.hasPassword === true && result.room.personal === false
      && Array.isArray(result.room.queue) && Array.isArray(result.room.users) && Array.isArray(result.messages)
      && typeof result.socketId === 'string' && result.socketId.length > 0
      && result.connectionId === peer.socket.id
      && result.room.users.some(user => user.id === result.socketId)
      && state?.roomId === roomId && Number.isInteger(state.version)
      && Number.isFinite(state.serverNowMs) && Number.isFinite(state.positionSec)
      && state.trackId === result.room.current?.queueId && typeof state.trackId === 'string' && state.trackId.length > 0,
    '入房 ACK 缺少有效的房间、身份、聊天或播放快照');
    return result;
  }

  async function add(peer, song, observers, requestedById, previousRoom) {
    const marks = observers.map(observer => observer.packets.length);
    await ack(peer.socket, 'add_song', { song });
    const rooms = await Promise.all(observers.map((observer, index) => receive(observer, 'room_update',
      room => room?.id === roomId && room.queue?.some(item => songKey(item) === songKey(song)), marks[index])));
    const item = rooms[0].queue.find(entry => songKey(entry) === songKey(song));
    const previousIds = queueIds(previousRoom);
    const nextIds = new Set(queueIds(rooms[0]));
    check(typeof item.queueId === 'string' && item.queueId.length > 0 && item.requestedById === requestedById
      && !previousIds.includes(item.queueId) && rooms[0].queue.length === previousIds.length + 1
      && nextIds.size === rooms[0].queue.length && previousIds.every(id => nextIds.has(id))
      && rooms.every(room => sameQueue(rooms[0], room)
        && room.queue.find(entry => entry.queueId === item.queueId)?.requestedById === requestedById),
    '点歌广播的队列项或请求者不一致');
    return { item, room: rooms[0] };
  }

  async function chat(peer, suffix, observers, userId) {
    const text = `${marker}-${suffix}`;
    const marks = observers.map(observer => observer.packets.length);
    const result = await ack(peer.socket, 'send_chat', { text });
    const matchesText = message => message?.text === text;
    const messages = await Promise.all(observers.map((observer, index) =>
      receive(observer, 'chat_message', matchesText, marks[index])));
    check(matchesText(result.message) && typeof result.message.id === 'string' && result.message.id.length > 0
      && result.message.userId === userId
      && messages.every(message => message.id === result.message.id && message.userId === userId),
    '聊天 ACK 与广播的消息 ID 或发送者不一致');
    await delay(QUIET_MS);
    check(observers.every((observer, index) => matching(observer, 'chat_message', matchesText, marks[index]).length === 1),
      '同一条文本被重复广播');
    return result.message.id;
  }

  async function playback(peer, event, payload, observers, previous) {
    const marks = observers.map(observer => observer.packets.length);
    await ack(peer.socket, event, payload);
    const states = await Promise.all(observers.map((observer, index) => receive(observer, 'playback_state',
      state => state?.roomId === roomId && state.version > previous.version, marks[index])));
    check(states[0].trackId === previous.trackId, '播放控制意外切换曲目');
    states.forEach(state => samePlayback(states[0], state));
    return states[0];
  }

  async function denied(peer, operations, owner, before, blockedText) {
    const observers = [owner, peer];
    const marks = observers.map(observer => observer.packets.length);
    for (const [event, payload, error] of operations) await ack(peer.socket, event, payload, error);
    await delay(QUIET_MS);
    const changed = observers.some((observer, index) => observer.packets.slice(marks[index]).some(({ event, data }) =>
      (event === 'playback_state' && data?.roomId === roomId && playbackDifference(before.playbackState, data))
      || ((event === 'room_update' || event === 'queue_snapshot') && Array.isArray(data?.queue)
        && (!sameQueue(data, before.room) || data.current?.queueId !== before.playbackState.trackId))
      || (event === 'chat_message' && blockedText && data?.text === blockedText)));
    check(!changed, '拒绝操作仍广播了播放、队列或聊天变化');
    const after = await join(owner, { rejoin: true });
    samePlayback(before.playbackState, after.playbackState);
    check(sameQueue(before.room, after.room)
      && (!blockedText || !after.messages.some(message => message.text === blockedText)),
    '拒绝操作改变了房主看到的房间快照');
  }

  try {
    await open('anonymous');
    const owner = await open('owner');
    let member = await open('member');
    const initial = await join(owner);
    check(initial.room.creatorId === initial.socketId && initial.room.queue.length === 0
      && songKey(initial.room.current) === songKey(initialSong) && initial.playbackState.status === 'paused'
      && Math.abs(initial.playbackState.positionSec - positionSec) <= 0.05,
    '房主、初始队列、暂停曲目或起始位置与夹具不一致');

    const wrong = await ack(member.socket, 'join_room', joinPayload(member, { password: `wrong-${marker}` }), '密码错误');
    check(wrong.needsPassword === true, '错密码 ACK 缺少 needsPassword');
    const joined = await join(member);
    const memberId = joined.socketId;
    check(memberId !== initial.socketId && !joined.room.adminIds?.includes(memberId)
      && joined.room.memberSeekEnabled === false, '成员必须是无调进度权限的普通账号');
    samePlayback(initial.playbackState, joined.playbackState);

    const resumed = await playback(owner, 'toggle_play', { isPlaying: true }, [owner, member], initial.playbackState);
    check(resumed.status === 'playing' && Math.abs(resumed.positionSec - positionSec) <= 0.35, '房主未从固定位置恢复播放');
    const requested = await add(member, songs[0], [owner, member], memberId, initial.room);
    const messageId = await chat(member, 'member', [owner, member], memberId);
    const before = await join(owner, { rejoin: true });
    samePlayback(resumed, before.playbackState);
    check(before.playbackState.positionSec > resumed.positionSec && sameQueue(before.room, requested.room),
      '播放未推进或房主快照中的队列不一致');
    await denied(member, [
      ['seek', { time: positionSec + 20 }, '房间未允许成员调节进度'],
      ['skip_song', { queueId: resumed.trackId }, '仅房主或管理员可切歌'],
    ], owner, before);

    let latestRoom = before.room;
    for (const [index, mode] of ['within', 'after'].entries()) {
      const connectionId = member.socket.id;
      const since = owner.packets.length;
      member.socket.disconnect();
      const disconnectedAt = performance.now();
      const queued = await add(owner, songs[index + 1], [owner], initial.socketId, latestRoom);
      const offlineMessageId = await chat(owner, mode, [owner], initial.socketId);
      if (mode === 'after') {
        await receive(owner, 'presence_update', presence => presence?.id === roomId
          && Array.isArray(presence.users) && !presence.users.some(user => user.id === memberId), since, GRACE_MS + ACK_MS);
        await delay(Math.max(0, GRACE_MS + 100 - (performance.now() - disconnectedAt)));
      }
      member = await open('member', index + 1);
      const rejoined = await join(member, { rejoin: true });
      check(mode !== 'within' || performance.now() - disconnectedAt < GRACE_MS, '首次重连超过 30 秒宽限');
      check(rejoined.socketId === memberId && rejoined.connectionId !== connectionId
        && sameQueue(rejoined.room, queued.room) && rejoined.messages.some(message => message.id === offlineMessageId),
      '重连未恢复稳定身份、队列或离线期间的聊天');
      samePlayback(resumed, rejoined.playbackState);
      latestRoom = rejoined.room;
      evidence.reconnects.push({ mode, connectionId: rejoined.connectionId, queueId: queued.item.queueId, messageId: offlineMessageId,
        version: rejoined.playbackState.version, positionSec: rejoined.playbackState.positionSec });
    }

    await ack(member.socket, 'leave_room', {});
    const leftSince = member.packets.length;
    await chat(owner, 'after-leave', [owner], initial.socketId);
    check(member.socket.connected && member.packets.length === leftSince, '显式离房的连接仍收到旧房事件或被断开');

    const readOnly = await join(member, { readOnly: true });
    check(readOnly.socketId !== memberId && readOnly.room.users.some(user => user.id === readOnly.socketId && user.readOnly === true),
      '只读端未获得独立的只读房间身份');
    const moved = await playback(owner, 'seek', { time: positionSec + 5 }, [owner, member], readOnly.playbackState);
    check(Math.abs(moved.positionSec - (positionSec + 5)) <= 0.35, '只读端未收到房主调整后的位置');
    const beforeReadOnly = await join(owner, { rejoin: true });
    const blockedText = `${marker}-rejected`;
    await denied(member, [
      ['add_song', { song: songs[3] }, '只读端无法执行此操作'],
      ['send_chat', { text: blockedText }, '只读端无法执行此操作'],
    ], owner, beforeReadOnly, blockedText);

    return { ...evidence, ownerId: initial.socketId, memberId, memberConnectionId: joined.connectionId,
      trackId: resumed.trackId, playbackVersion: resumed.version, queueId: requested.item.queueId, messageId,
      passed: ['missing-session', 'wrong-password', 'playback-clock', 'queue', 'chat-ack-broadcast',
        'member-denials', 'reconnect-within-grace', 'reconnect-after-grace', 'explicit-leave', 'read-only-denials'] };
  } finally {
    for (const { socket } of peers) socket.disconnect();
  }
}

async function main() {
  const [origin, transport, ...extra] = process.argv.slice(2);
  if (origin === '--help' && !transport) {
    console.log(USAGE);
    return;
  }
  loopbackOrigin(origin);
  check((transport === 'websocket' || transport === 'polling') && extra.length === 0 && !stdin.isTTY,
    '用法见 --help。通过 stdin 传入隔离输入 JSON');
  let input = '';
  stdin.setEncoding('utf8');
  for await (const chunk of stdin) {
    input += chunk;
    check(input.length <= 64 * 1024, '隔离输入超过 64 KiB');
  }
  let fixture;
  try {
    fixture = JSON.parse(input);
  } catch {
    throw new SmokeFailure('隔离输入不是有效 JSON');
  }
  console.log(JSON.stringify(await runRoomRealtimeSmoke({ origin, transport, fixture }), null, 2));
}

if (process.argv[1] && import.meta.url === pathToFileURL(process.argv[1]).href) {
  main().catch(error => {
    console.error(`房间联调失败：${error instanceof SmokeFailure ? error.message : '输入或传输异常'}`);
    process.exitCode = 1;
  });
}
