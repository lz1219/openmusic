import { songKey } from '../api/music';
import type { Song } from '../types';

const LIMIT = 45;
const key = (accountId: string) => `openmusic:listening-history:v1:${accountId}`;

export function readListeningHistory(accountId: string | null): Song[] {
  if (!accountId) return [];
  try {
    const raw: unknown = JSON.parse(localStorage.getItem(key(accountId)) || '[]');
    if (!Array.isArray(raw)) return [];
    return raw.filter((song): song is Song => Boolean(song?.id && song?.source && song?.name)).slice(0, LIMIT);
  } catch {
    return [];
  }
}

export function recordListeningHistory(accountId: string | null, song: Song): void {
  if (!accountId) return;
  const { id, source, name, artist, album, pic, duration } = song;
  const entry = { id, source, name, artist, album, pic, duration };
  const history = readListeningHistory(accountId).filter((prior) => songKey(prior) !== songKey(song));
  try {
    localStorage.setItem(key(accountId), JSON.stringify([entry, ...history].slice(0, LIMIT)));
  } catch {
    // 播放不依赖本机历史。
  }
}
