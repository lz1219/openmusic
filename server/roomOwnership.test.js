import assert from 'node:assert/strict';
import test from 'node:test';
import { adminDestroyRoom, canRecoverCreatorByDevice, createRoom, getRoomInternal } from './roomManager.js';

test('已绑定账户的房间不能仅凭原设备改写房主身份', () => {
  assert.equal(canRecoverCreatorByDevice({
    creatorId: 'account_user_a',
    creatorDeviceId: 'device_1234',
    ownerAccountId: 'account_a',
  }, 'account_user_b', 'device_1234'), false);
});

test('未绑定账户的旧房间仍可由原设备恢复到当前身份', () => {
  assert.equal(canRecoverCreatorByDevice({
    creatorId: 'guest_1234',
    creatorDeviceId: 'device_1234',
    ownerAccountId: null,
  }, 'account_user_a', 'device_1234'), true);
});

test('快速共听在房间开放前继承独听曲目和暂停进度，并关闭首曲随机漫游', async (t) => {
  const owner = { creatorId: 'quick_owner', ownerAccountId: 'account_quick_owner' };
  const { id } = await createRoom({ ...owner, personal: true });
  t.after(() => adminDestroyRoom(id));
  const source = getRoomInternal(id);
  source.current = {
    queueId: 'private-track',
    id: 'track-11',
    source: 'netease',
    name: '独听曲目',
    artist: '测试作者',
    pic: 'https://example.com/cover.png',
    duration: 180_000,
  };
  source.currentTime = 56.75;

  const room = await createRoom({ ...owner, quickSource: source });
  t.after(() => adminDestroyRoom(room.id));
  assert.equal(room.current.id, 'track-11');
  assert.notEqual(room.current.queueId, source.current.queueId);
  assert.equal(room.currentTime, 56.75);
  assert.equal(room.isPlaying, false);
  assert.equal(room.neteaseFmMode, 'OFF');
  assert.equal(room.playMode, 'order');
  assert.equal(room.personal, false);

  source.isPlaying = true;
  source.startedAt = Date.now() - 56_750;
  const playing = await createRoom({ ...owner, quickSource: source });
  t.after(() => adminDestroyRoom(playing.id));
  assert.equal(playing.isPlaying, true);
  assert.ok(playing.currentTime >= 56.75 && playing.currentTime < 58, '播放时钟应保留源房间进度');
});
