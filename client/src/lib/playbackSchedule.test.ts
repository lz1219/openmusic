import assert from 'node:assert/strict';
import test from 'node:test';
import type { RoomState } from '../types';

Object.assign(globalThis, { __APP_VERSION_NOTES__: [] });
const { useAudioStore } = await import('../stores/audioStore');
const { useRoomStore } = await import('../stores/roomStore');
const { hasPendingPlaybackSnapshot, resetPlaybackScheduling, schedulePlaybackState } = await import('./playbackSchedule');
const { applyPlaybackState, getClientPlaybackState, playbackStateFromRoom, resetPlaybackStateCache } = await import('./playbackState');

test('the last track can stop without a new audio source', () => {
  const room = { id: 'ABC123', current: null, isPlaying: true, currentTime: 80 } as RoomState;
  useRoomStore.getState().setRoom(room);
  try {
    schedulePlaybackState(playbackStateFromRoom(room.id, '', false, 0, 21));
    assert.equal(getClientPlaybackState()?.version, 21);
    assert.equal(useRoomStore.getState().room?.isPlaying, false);
    assert.equal(useRoomStore.getState().room?.currentTime, 0);
    assert.equal(useAudioStore.getState().playbackVersion, 21);
    assert.equal(hasPendingPlaybackSnapshot(), false);
  } finally {
    useRoomStore.getState().setRoom(null);
    resetPlaybackScheduling();
    resetPlaybackStateCache();
  }
});

test('new room playback has its own version and ignores late packets from the old room', () => {
  const room = { id: 'DEF456', current: null, isPlaying: false, currentTime: 0 } as RoomState;
  useRoomStore.getState().setRoom(room);
  try {
    assert.equal(applyPlaybackState(playbackStateFromRoom('ABC123', 'old', true, 12, 20)), true);
    schedulePlaybackState(playbackStateFromRoom(room.id, '', false, 0, 1));
    assert.equal(getClientPlaybackState()?.roomId, room.id);
    assert.equal(getClientPlaybackState()?.version, 1);
    schedulePlaybackState(playbackStateFromRoom('ABC123', '', false, 0, 22));
    assert.equal(getClientPlaybackState()?.roomId, room.id);
    assert.equal(getClientPlaybackState()?.version, 1);
    assert.equal(hasPendingPlaybackSnapshot(), false);
  } finally {
    useRoomStore.getState().setRoom(null);
    resetPlaybackScheduling();
    resetPlaybackStateCache();
  }
});
