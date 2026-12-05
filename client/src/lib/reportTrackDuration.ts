import type { Socket } from 'socket.io-client';
import { useRoomStore } from '../stores/roomStore';

let socketGetter: (() => Socket | null) | null = null;
let lastReport: { connectionId: string; queueId: string; durationMs: number } | null = null;

export function bindReportTrackDurationSocket(getSocket: () => Socket | null) {
  socketGetter = getSocket;
  lastReport = null;
}

/** 将音频真实时长回传服务端，供自动切歌（不触发 room_update） */
export function reportTrackDurationToServer(queueId: string, durationMs: number) {
  const roundedMs = Math.round(durationMs);
  if (!queueId || !Number.isFinite(roundedMs) || roundedMs < 1000 || roundedMs > 86400000) return;
  const { isPlaybackLeader, room } = useRoomStore.getState();
  if (!isPlaybackLeader || room?.current?.queueId !== queueId) return;

  const socket = socketGetter?.();
  if (!socket?.connected || !socket.id) return;
  if (lastReport?.connectionId === socket.id
    && lastReport.queueId === queueId
    && Math.abs(roundedMs - lastReport.durationMs) < 50) return;
  const report = { connectionId: socket.id, queueId, durationMs: roundedMs };
  lastReport = report;
  socket.timeout(5000).emit(
    'report_track_duration',
    { queueId, durationMs: roundedMs },
    (error: Error | null, acknowledgement?: { success?: boolean }) => {
      if ((error || !acknowledgement?.success) && lastReport === report) lastReport = null;
    },
  );
}
